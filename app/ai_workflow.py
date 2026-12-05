"""Bounded LangGraph workflow. AI review is advisory; approval remains in SQLite."""
import json
import re
import unicodedata
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.llm import DM_INVITATION, LLMError, LLMIncomplete, compose_message, validate_result


ISSUES = {'unsupported_claim', 'sender_claim', 'injected_instruction',
          'misleading_quote', 'irrelevant_source', 'missing_invitation', 'evidence_level_mismatch'}


class FlowState(TypedDict, total=False):
    payload: dict
    username: str
    selection: dict
    candidate: dict | None
    issues: list[str]
    repaired: bool
    mode: str
    result: dict


def validate_message(result, selection, invitation=DM_INVITATION):
    if not isinstance(result, dict) or set(result) != {'opening', 'claims'}:
        raise LLMError('Invalid message shape.')
    body, claims = result['opening'], result['claims']
    if (not isinstance(body, str) or not 1 <= len(body.strip()) <= 1500
            or not isinstance(claims, list) or not 1 <= len(claims) <= 5):
        raise LLMError('Message or claims exceed limits.')
    if (any(unicodedata.category(c).startswith('C') and c not in '\n\t' for c in body)
            or re.search(r'https?://|www\.|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}', body, re.I)):
        raise LLMError('AI messages must not contain links, email addresses or control characters.')
    if re.search(r"\b(?:fund|we|our|ours|my|i am)\b|\bi['’]m\b", body, re.I) or re.search(r"\b(?:us|Us)\b", body):
        raise LLMError('Sender wording is reserved for the fixed invitation.')
    if selection['source_id'].startswith('profile:') and re.search(r'\bpost\b', body, re.I):
        raise LLMError('The selected source is a profile bio, not a post.')
    checked = []
    for claim in claims:
        if not isinstance(claim, dict) or set(claim) != {'text', 'source_id', 'quote'}:
            raise LLMError('Invalid claim shape.')
        if not isinstance(claim['text'], str) or not isinstance(claim['quote'], str):
            raise LLMError('Invalid claim shape.')
        text, quote = comparable(claim['text']), comparable(claim['quote'])
        if len(text) < 3 or text not in comparable(body):
            raise LLMError('A claim is not part of the written message.')
        if len(quote) < 3 or quote not in comparable(selection['quote']):
            raise LLMError('A claim quote does not match the selected post or bio.')
        # Only one source was selected, so every claim belongs to it whatever ID the model wrote.
        checked.append({**claim, 'source_id': selection['source_id']})
    return {'body': body.strip() + '\n\n' + (invitation or DM_INVITATION), 'claims': checked}


def comparable(text):
    """Compare words, not typography: case, curly quotes, dashes, spacing and edge punctuation."""
    text = unicodedata.normalize('NFKC', str(text)).casefold()
    text = text.translate(str.maketrans({'\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"',
                                         '\u2013': '-', '\u2014': '-', '\u2026': '...'}))
    text = ' '.join(text.split())
    return text.strip(' .,;:!?"\'()-…')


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
    invitation = payload.get('invitation') or DM_INVITATION

    def emit(step, **details):
        events.append({'step': step, **details})
        if record:
            record({'workflow_version': 2, 'steps': list(events)})

    def select(state):
        try:
            selection = (validate_result(client.generate(payload), payload) if payload['sources'] else
                         {'status': 'needs_research', 'fit_signal': 'unclear', 'evidence_level': 'insufficient',
                          'outreach_mode': 'none', 'reason_code': 'insufficient_context', 'unknowns': ['current_product']})
        except LLMError:
            emit('select', outcome='unavailable_or_invalid')
            raise
        emit('select', result=selection)
        return {'selection': selection, 'repaired': False}

    def abstain(state):
        result = {**state['selection'], 'status': 'needs_research', 'outreach_mode': 'none'}
        if state.get('issues'):
            result['review_issues'] = state['issues']
        emit('abstain', result=result)
        return {'result': result}

    def write(state):
        selection = state['selection']
        source = next(item for item in payload['sources'] if item['source_id'] == selection['source_id'])
        request = {'sender': {'name': 'GenAI Fund'}, 'recipient_handle': username,
                   'evidence': selection, 'outreach_mode': selection['outreach_mode'], 'source_kind': source['kind'],
                   'campaign_goal': payload.get('goal', '')}
        if state.get('repaired'):
            request['repair_issues'] = state['issues']
        step = 'repair' if state.get('repaired') else 'write'
        try:
            raw = client.write(request)
        except LLMIncomplete as exc:
            # A reply cut off at the token cap: use the one allowed rewrite instead of the template.
            emit(step, outcome='invalid_output', detail=str(exc))
            return {'candidate': None, 'issues': ['invalid_output: ' + str(exc)], 'mode': 'invalid'}
        except LLMError:
            emit(step, outcome='provider_error')
            return {'mode': 'fallback', 'candidate': None}
        try:
            candidate = validate_message(raw, selection, invitation)
        except LLMError as exc:
            emit(step, outcome='invalid_output', detail=str(exc),
                 raw=json.dumps(raw, ensure_ascii=False)[:800] if isinstance(raw, (dict, list)) else str(raw)[:800])
            return {'candidate': None, 'issues': ['invalid_output: ' + str(exc)], 'mode': 'invalid'}
        emit(step, outcome='valid_structure', candidate=candidate)
        return {'candidate': candidate, 'mode': 'review'}

    def review(state):
        source = next(item for item in payload['sources'] if item['source_id'] == state['selection']['source_id'])
        try:
            result = validate_review(client.review({'sender': {'name': 'GenAI Fund'},
                'audience': payload['audience'], 'source': source, 'evidence': state['selection'],
                'invitation': invitation, 'candidate': state['candidate']}))
        except LLMError:
            emit('review', outcome='unavailable_or_invalid')
            return {'mode': 'fallback'}
        emit('review', result=result)
        if 'irrelevant_source' in result['issues'] or 'misleading_quote' in result['issues']:
            return {'mode': 'abstain', 'issues': result['issues']}
        return {'issues': result['issues'], 'mode': 'pass' if result['verdict'] == 'pass' else 'invalid'}

    def repair(state):
        return write({**state, 'repaired': True}) | {'repaired': True}

    def finish(state):
        selection = state['selection']
        fallback = state['mode'] != 'pass'
        result = {**selection, 'body': compose_message(selection, username, invitation) if fallback else state['candidate']['body'],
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
    result = state['result']
    if result.get('source_id'):
        source = next(item for item in payload['sources'] if item['source_id'] == result['source_id'])
        result = {**result, 'source_url': source['url'], 'source_kind': source['kind']}
    return {**result, 'workflow_version': 2, 'steps': events}
