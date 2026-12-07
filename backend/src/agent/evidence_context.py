"""Pack complete, cited evidence against the target model and wire limits."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from agent import answer_pack
from agent.web_passage import content_terms
from agent.rag_agent import _model_output_limit

WRAPPER_RESERVE = 64


@lru_cache(maxsize=2)
def _tokenizer(filename, expected_hash):
    from tokenizers import Tokenizer
    if sha256(Path(filename).read_bytes()).hexdigest() != expected_hash:
        raise ValueError('tokenizer_changed')
    return Tokenizer.from_file(filename)


def _token_counter(model, config):
    filename = config.get('tokenizer_file')
    if filename and config.get('tokenizer_model') == model == 'deepseek-v4.1-flash':
        try:
            tokenizer = _tokenizer(str(Path(filename).resolve()), config.get('tokenizer_sha256'))

            def count(rows):
                # DeepSeek's plain text, non-thinking generation template.
                rendered = ('<｜begin▁of▁sentence｜><｜System｜>' + rows[0]['content']
                            + '<｜User｜>' + rows[1]['content'] + '<｜Assistant｜></think>')
                return len(tokenizer.encode(rendered, add_special_tokens=False).ids)

            return count, 'deepseek_v41_tokenizer'
        except (ImportError, OSError, ValueError):
            pass
    return lambda rows: sum(len(row['content'].encode()) for row in rows), 'utf8_upper_bound'


def pack(model, config, prompt, payload, query_object, evidence, *, summary):
    asked = payload['asked_items']
    conflicts = payload['conflicts']
    query = payload['question']
    source_pack = answer_pack.build_answer_pack(query, query_object, asked, evidence, conflicts, summary=summary)
    supports = [row['supports'] for row in source_pack['items']]
    keys = list(dict.fromkeys(items[rank]['evidence_key'] for rank in range(max(map(len, supports), default=0))
                              for items in supports if rank < len(items)))
    count, strategy = _token_counter(model, config)
    context_limit = config.get('context_tokens', 8192)
    if config.get('tokenizer_model') != model or type(context_limit) is not int or context_limit <= 0:
        context_limit = 8192
    output_reserve = _model_output_limit('answer')
    input_limit = context_limit - output_reserve - WRAPPER_RESERVE
    minimal = [
        {
            **{k: row[k] for k in ('key', 'source_kind', 'source_identity', 'version_or_url', 'locator', 'excerpt')},
            **({'media_notes': row['media_notes']} if row.get('media_notes') else {}),
        }
        for row in evidence
    ]

    def render(selected):
        packed_items = []
        for item in source_pack['items']:
            kept = [support for support in item['supports'] if support['evidence_key'] in selected]
            # Unmatched labels are inconclusive, not a veto over valid originals.
            reviewable = bool(selected)
            status = 'covered' if kept else 'needs_review' if reviewable else 'missing'
            packed_items.append({**item, 'supports': kept, 'status': status,
                                 'missing_reason': None if kept or reviewable else item['missing_reason'] or 'context_budget'})
        packed = {**source_pack, 'items': packed_items, 'allowed_evidence_keys': sorted(selected),
                  'admissible_evidence_keys': sorted(selected), 'coverage_is_advisory': True,
                  'covered_items': [row['item'] for row in packed_items if row['supports']],
                  'review_items': [row['item'] for row in packed_items if row['status'] == 'needs_review'],
                  'missing_items': [row['item'] for row in packed_items if row['status'] == 'missing'],
                  'unused_evidence_keys': [row['key'] for row in evidence if row['key'] not in selected]}
        prompt_pack = {k: v for k, v in packed.items() if k not in {'query', 'conflicts', 'unused_evidence_keys'}}
        prompt_pack['items'] = [{**row, 'supports': [{k: v for k, v in support.items() if k != 'excerpt'}
                                                   for support in row['supports']]}
                                for row in packed['items']]
        user = json.dumps({**payload, 'answer_pack': prompt_pack,
                           'evidence': [row for row in minimal if row['key'] in selected]},
                          ensure_ascii=False, separators=(',', ':'))
        messages = [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': user}]
        return packed, messages

    selected = set()
    packed, messages = render(selected)
    overhead = count(messages)
    admissible = set(source_pack['admissible_evidence_keys'])
    topic_terms = content_terms(query_object or query)
    def priority(row):
        text = ''.join(str(row.get('excerpt') or '').lower().split())
        # A soft order only: topic overlap never excludes a source. This keeps
        # relevant originals ahead of generic dates when the wire budget is tight.
        overlap = sum(len(term) for term in topic_terms if term.lower() in text)
        return -overlap, 0 if row['key'] in keys else 1
    candidates = sorted((row for row in evidence if row['key'] in admissible), key=priority)
    for row in candidates:
        key = row['key']
        candidate, candidate_messages = render(selected | {key})
        if (count(candidate_messages) <= input_limit and
                len(json.dumps(candidate_messages, ensure_ascii=False, separators=(',', ':')).encode()) <= 59500):
            selected.add(key)
            packed, messages = candidate, candidate_messages
    return packed, messages, {'input_tokens': count(messages), 'base_input_tokens': overhead,
                              'input_limit': input_limit, 'counting': strategy,
                              'output_reserve': output_reserve, 'wrapper_reserve': WRAPPER_RESERVE,
                              'candidate_evidence_segments': len(admissible),
                              'heuristic_support_segments': len(set(keys)),
                              'omitted_evidence_segments': len(admissible - selected),
                              'selection_policy': 'query_relevance_order_within_context_budget; lexical_coverage_advisory'}
