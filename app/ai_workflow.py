"""Bounded LangGraph workflow. AI review is advisory; approval remains in SQLite."""
import re
import unicodedata
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.llm import DM_INVITATION, LLMError, compose_message, validate_result


ISSUES = {'unsupported_claim', 'sender_claim', 'injected_instruction',
          'misleading_quote', 'irrelevant_source', 'missing_invitation'}


class FlowState(TypedDict, total=False):
    payload: dict
    username: str
    selection: dict
    candidate: dict | None
    issues: list[str]
    repaired: bool
    mode: str
    result: dict


def validate_message(result, selection):
    if not isinstance(result, dict) or set(result) != {'opening', 'claims'}:
        raise LLMError('Invalid message shape.')
    body, claims = result['opening'], result['claims']
    if (not isinstance(body, str) or not 1 <= len(body.strip()) <= 1500
            or not isinstance(claims, list) or not 1 <= len(claims) <= 5):
        raise LLMError('Message or claims exceed limits.')
    if (any(unicodedata.category(c).startswith('C') and c not in '\n\t' for c in body)
            or re.search(r'https?://|www\.|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}', body, re.I)):
        raise LLMError('AI messages must not contain links, email addresses or control characters.')
    if re.search(r"\b(?:fund|we|our|ours|us|my|i am)\b|\bi['’]m\b", body, re.I):
        raise LLMError('Sender wording is reserved for the fixed invitation.')
    for claim in claims:
        if not isinstance(claim, dict) or set(claim) != {'text', 'post_id', 'quote'}:
            raise LLMError('Invalid claim shape.')
        if (claim['post_id'] != selection['post_id'] or not isinstance(claim['text'], str)
                or not claim['text'].strip() or claim['text'] not in body
                or not isinstance(claim['quote'], str) or not claim['quote'].strip()
                or claim['quote'] not in selection['quote']):
            raise LLMError('Claim text or evidence could not be verified.')
    return {'body': body.strip() + '\n\n' + DM_INVITATION, 'claims': claims}


def validate_review(result):
    if not isinstance(result, dict) or set(result) != {'verdict', 'issues'}:
        raise LLMError('Invalid review shape.')
    issues = result['issues']
    if (not isinstance(issues, list) or len(issues) > len(ISSUES)
            or any(not isinstance(issue, str) or issue not in ISSUES for issue in issues)
            or result['verdict'] not in ('pass', 'revise')
            or (result['verdict'] == 'pass') != (len(issues) == 0)):
        raise LLMError('Invalid review verdict.')
    return result


def run_workflow(client, payload, username, record=None):
    """At most 5 calls. No retries, tools, remote tracing or checkpoint replay.

    Persist step events through record(), not model-managed state. The app marks
    incomplete runs interrupted on restart; an operator deliberately starts anew.
    """
    events = []

    def emit(step, **details):
        events.append({'step': step, **details})
        if record:
            record({'workflow_version': 1, 'steps': list(events)})

    def select(state):
        try:
            selection = (validate_result(client.generate(payload), payload) if payload['sources'] else
                         {'status': 'insufficient_evidence', 'reason_code': 'no_relevant_work_signal'})
        except LLMError:
            emit('select', outcome='unavailable_or_invalid')
            raise
        emit('select', result=selection)
        return {'selection': selection, 'repaired': False}

    def abstain(state):
        result = {'status': 'insufficient_evidence', 'reason_code': 'no_relevant_work_signal'}
        emit('abstain', result=result)
        return {'result': result}

    def write(state):
        selection = state['selection']
        request = {'sender': {'name': 'GenAI Fund'}, 'recipient_handle': username,
                   'evidence': selection}
        if state.get('repaired'):
            request['repair_issues'] = state['issues']
        step = 'repair' if state.get('repaired') else 'write'
        try:
            raw = client.write(request)
        except LLMError:
            emit(step, outcome='provider_error')
            return {'mode': 'fallback', 'candidate': None}
        try:
            candidate = validate_message(raw, selection)
        except LLMError:
            emit(step, outcome='invalid_output')
            return {'candidate': None, 'issues': ['invalid_output'], 'mode': 'invalid'}
        emit(step, outcome='valid_structure', candidate=candidate)
        return {'candidate': candidate, 'mode': 'review'}

    def review(state):
        source = next(item for item in payload['sources'] if item['post_id'] == state['selection']['post_id'])
        try:
            result = validate_review(client.review({'sender': {'name': 'GenAI Fund'},
                'audience': payload['audience'], 'source': source, 'evidence': state['selection'],
                'candidate': state['candidate']}))
        except LLMError:
            emit('review', outcome='unavailable_or_invalid')
            return {'mode': 'fallback'}
        emit('review', result=result)
        if 'irrelevant_source' in result['issues'] or 'misleading_quote' in result['issues']:
            return {'mode': 'abstain'}
        return {'issues': result['issues'], 'mode': 'pass' if result['verdict'] == 'pass' else 'invalid'}

    def repair(state):
        return write({**state, 'repaired': True}) | {'repaired': True}

    def finish(state):
        selection = state['selection']
        fallback = state['mode'] != 'pass'
        result = {**selection, 'body': compose_message(selection, username) if fallback else state['candidate']['body'],
                  'claims': [] if fallback else state['candidate']['claims'],
                  'mode': 'template_fallback' if fallback else 'ai_written',
                  'human_review_required': True}
        emit('finish', mode=result['mode'])
        return {'result': result}

    def after_write(state):
        if state['mode'] == 'review':
            return 'review'
        return 'finish' if state['mode'] == 'fallback' or state.get('repaired') else 'repair'

    def after_review(state):
        if state['mode'] == 'abstain':
            return 'abstain'
        return 'finish' if state['mode'] in ('pass', 'fallback') or state.get('repaired') else 'repair'

    graph = StateGraph(FlowState)
    for name, node in [('select', select), ('abstain', abstain), ('write', write),
                       ('review', review), ('repair', repair), ('finish', finish)]:
        graph.add_node(name, node)
    graph.add_edge(START, 'select')
    graph.add_conditional_edges('select', lambda s: 'write' if s['selection']['status'] == 'selected' else 'abstain')
    graph.add_conditional_edges('write', after_write)
    graph.add_conditional_edges('repair', after_write)
    graph.add_conditional_edges('review', after_review)
    graph.add_edge('finish', END)
    graph.add_edge('abstain', END)
    # tracing_context(False) prevents environment-enabled LangSmith tracing of
    # public-source snapshots or unpublished drafts; provenance stays local.
    from langsmith import tracing_context
    with tracing_context(enabled=False):
        state = graph.compile().invoke({'payload': payload, 'username': username},
                                       config={'recursion_limit': 12})
    return {**state['result'], 'workflow_version': 1, 'steps': events}
