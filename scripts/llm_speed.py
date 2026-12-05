"""Time the app's real AI calls against the configured model. Public sample data only.

Usage (the key stays in your own shell):
  LLM_BASE_URL=http://127.0.0.1:8000/v1 LLM_API_KEY=... LLM_MODEL=... \
      .venv/bin/python -m scripts.llm_speed            # add --ideas to print raw search ideas
"""
import time

from app.config import load_settings
from app.llm import LLMClient, LLMError

AUDIENCE = 'Founders and researchers building robotics or embodied AI in Southeast Asia'
PEOPLE = [
    ('Co-founder @ WareBot. Building warehouse picking robots in HCMC.',
     ['We shipped our second picking arm to a customer. 40% faster than v1.']),
    ('Daily AI and robotics headlines. DM for paid promos.', ['Top 10 robotics startups to watch this week']),
    ('PhD student, embodied AI @ NUS. Sim to real for manipulation.',
     ['New paper: our sim to real policy picks unseen objects with 87% success.']),
    ('I like coffee and code.', ['Made a todo app with an AI agent this weekend lol']),
    ('Indie dev making a cozy farming game in Godot.', ['Added a new boss elevator animation today!']),
]


def timed(label, call):
    start = time.perf_counter()
    try:
        result = call()
        ok = True
    except LLMError as exc:
        result, ok = str(exc), False
    seconds = time.perf_counter() - start
    print(f'{label:<38} {seconds:6.1f}s  {"ok" if ok else "FAILED"}  {str(result)[:160]}')
    return seconds, ok


def show_raw_ideas(client):
    """Print the model's raw search ideas and which ones the safety checks drop."""
    import json
    from app.llm import QUERY_PROMPT, validate_queries
    raw = client.complete(QUERY_PROMPT, {'audience': AUDIENCE, 'goal': 'Invite them to a build week',
                                         'current_query': 'robotics', 'liked_examples': [], 'skipped_examples': []},
                          max_tokens=900)
    print(json.dumps(raw, indent=2, ensure_ascii=False)[:3000])
    for item in (raw.get('queries', []) if isinstance(raw, dict) else []):
        try:
            validate_queries({'queries': [item]})
            print('KEPT   ', str(item.get('query', ''))[:100])
        except LLMError:
            print('DROPPED', str(item.get('query', ''))[:100] if isinstance(item, dict) else item)


DRAFT_PAYLOAD = {'audience': AUDIENCE, 'goal': 'Invite them to a build week',
                 'invitation': 'Would you be open to a conversation with GenAI Fund?',
                 'sources': [{'source_id': '111', 'post_id': '111', 'kind': 'post',
                              'url': 'https://x.com/i/status/111', 'posted_at': '',
                              'text': 'We shipped our second picking arm to a customer. 40% faster than v1.'},
                             {'source_id': 'profile:222', 'kind': 'profile', 'url': 'https://x.com/i/user/222',
                              'posted_at': '', 'text': 'Co-founder @ WareBot. Building warehouse picking robots in HCMC.'}]}


def show_draft_steps(client):
    """Print every drafting step and why a draft was rejected."""
    import json
    from app.ai_workflow import run_workflow
    result = run_workflow(client, DRAFT_PAYLOAD, 'warebot_founder')
    for step in result.get('steps', []):
        print(json.dumps(step, ensure_ascii=False)[:600])
    print('\nFinal:', result.get('mode', result.get('status')))
    print(result.get('body', ''))


def compare_write_formats(client):
    """Send the same writing request three ways and print what comes back."""
    import json
    from app.llm import WRITE_PROMPT, WRITE_SCHEMA
    request = {'sender': {'name': 'GenAI Fund'}, 'recipient_handle': 'warebot_founder',
               'evidence': {'status': 'selected', 'fit_signal': 'potentially_relevant', 'evidence_level': 'project_work',
                            'outreach_mode': 'project_specific', 'unknowns': [], 'source_id': '111',
                            'quote': DRAFT_PAYLOAD['sources'][0]['text']},
               'outreach_mode': 'project_specific', 'source_kind': 'post', 'campaign_goal': 'Invite them to a build week'}
    variants = [('json_schema', {'type': 'json_schema', 'json_schema': {'name': 'opening', 'strict': True,
                                                                         'schema': WRITE_SCHEMA}}),
                ('json_object', {'type': 'json_object'}), ('no format', {})]
    for name, response_format in variants:
        start = time.perf_counter()
        try:
            raw = client.complete(WRITE_PROMPT, request, formats=[response_format])
            text = json.dumps(raw, ensure_ascii=False)
        except LLMError as exc:
            text = 'ERROR ' + str(exc)
        print(f'--- {name} ({time.perf_counter() - start:.1f}s)\n{text[:700]}\n')


def main():
    import sys
    settings = load_settings()
    if not settings.llm_configured:
        print('Set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL first.')
        return 1
    client = LLMClient(settings)
    print(f'Model: {settings.llm_model} at {settings.llm_base_url}\n')
    if '--ideas' in sys.argv:
        show_raw_ideas(client)
        return 0
    if '--write-formats' in sys.argv:
        compare_write_formats(client)
        return 0
    if '--draft' in sys.argv:
        show_draft_steps(client)
        return 0
    timed('Warm up (first call loads caches)', lambda: client.screen(PEOPLE[0][0], [{'text': PEOPLE[0][1][0]}], AUDIENCE))
    screen_times, failures = [], 0
    for index, (bio, posts) in enumerate(PEOPLE, 1):
        seconds, ok = timed(f'Screen person {index}', lambda: client.screen(bio, [{'text': p} for p in posts], AUDIENCE))
        screen_times.append(seconds)
        failures += not ok
    ideas_seconds, ideas_ok = timed('Suggest searches', lambda: [i['query'][:40] for i in client.suggest_queries(
        {'audience': AUDIENCE, 'goal': 'Invite them to a build week', 'current_query': 'robotics',
         'liked_examples': [], 'skipped_examples': []})])
    draft_payload = {'audience': AUDIENCE, 'goal': 'Invite them to a build week',
                     'invitation': 'Would you be open to a conversation with GenAI Fund?',
                     'sources': [{'source_id': '111', 'post_id': '111', 'kind': 'post',
                                  'url': 'https://x.com/i/status/111', 'posted_at': '',
                                  'text': 'We shipped our second picking arm to a customer. 40% faster than v1.'},
                                 {'source_id': 'profile:222', 'kind': 'profile', 'url': 'https://x.com/i/user/222',
                                  'posted_at': '', 'text': 'Co-founder @ WareBot. Building warehouse picking robots in HCMC.'}]}

    def draft():
        from app.ai_workflow import run_workflow
        result = run_workflow(client, DRAFT_PAYLOAD, 'warebot_founder')
        return f"{result.get('mode', result.get('status'))}: {result.get('body', '')!r}"
    draft_seconds, draft_ok = timed('Write one message (up to 5 calls)', draft)
    average = sum(screen_times) / len(screen_times)
    print(f'\nScreening: {average:.1f}s per person on average, {failures} failed of {len(screen_times)}')
    print(f'Estimate for 40 people one at a time: {average * 40 / 60:.1f} minutes')
    print(f'Suggest searches: {ideas_seconds:.1f}s ({"ok" if ideas_ok else "failed"})')
    print(f'Write one message: {draft_seconds:.1f}s ({"ok" if draft_ok else "failed"}); '
          '"ai_written" is best, "template_fallback" means the AI draft failed its checks')
    print('Reference, Qwen3.8 27B 4bit on mlx-vlm (measured earlier): about 16s per person, about 37s for search ideas.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
