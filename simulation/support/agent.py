"""Offline synthetic policy agent. Only retrieved extracts can reach the caller."""
import json
import re
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from rag_ingest import split_document
from run_eval import correct

MODEL = 'SmolLM2-360M-Instruct-Q5_K_M'
NO_HIT = 'I could not verify that in the card policies.'


@dataclass(frozen=True)
class Passage:
    source: str
    heading: str
    quote: str
    column: str = ''
    value: str = ''

    def text(self):
        return f'{self.quote} — {self.column}: {self.value}' if self.column else self.quote

    def answer(self):
        return f'{self.text()} ({self.source})'


def passages(chunk):
    heading, body = chunk['text'].split('\n', 1)
    if not body.startswith('|'):
        yield Passage(chunk['chunk_id'], heading, body)
        return
    # Keep each price tied to its column, even when a table contains both card types.
    columns, _, *rows = [[v.strip() for v in line.strip('|').split('|')] for line in body.splitlines()]
    for item, *values in rows:
        for column, value in zip(columns[1:], values, strict=True):
            yield Passage(chunk['chunk_id'], heading, item, column, value)


class Policies:
    def __init__(self):
        docs = {p.stem: p.read_text() for p in sorted(Path('generator/knowledge').glob('*.md'))}
        chunks = [c for name, text in docs.items() for c in split_document(name, text)]
        self.sources = {c['chunk_id']: c for c in chunks}
        assert len(self.sources) == len(chunks) and len(docs) == 5
        self.items = [p for c in chunks for p in passages(c)]
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        self.encoder = ort.InferenceSession('/assets/model_quint8_avx2.onnx', opts, providers=['CPUExecutionProvider'])
        self.tokenizer = Tokenizer.from_file('/assets/tokenizer.json')
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding()
        self.matrix = np.vstack([self.encode([f'{p.heading}\n{p.text()}' for p in self.items[i:i+8]])
                                 for i in range(0, len(self.items), 8)])
        print(json.dumps(dict(documents=len(docs), chunks=len(chunks), passages=len(self.items),
                              embedding=self.matrix.shape[1], model=MODEL)))

    def encode(self, texts):
        batch = self.tokenizer.encode_batch(texts)
        mask = np.array([x.attention_mask for x in batch], dtype=np.int64)
        data = {'input_ids': np.array([x.ids for x in batch], dtype=np.int64),
                'attention_mask': mask, 'token_type_ids': np.zeros_like(mask)}
        states = self.encoder.run(None, data)[0]
        summed = np.einsum('ijk,ij->ik', states, mask.astype(np.float32))
        return summed / np.linalg.norm(summed, axis=1, keepdims=True)

    def search_policy(self, question):
        scores = self.matrix @ self.encode([question])[0]
        products = set(re.findall(r'\b(?:credit|debit) cards?\b', question.lower().replace('cards', 'card')))
        candidates = [(float(score), p) for score, p in zip(scores, self.items)
                      if score >= 0.45 and (not products or not p.column.endswith('card')
                                            or p.column.lower() in products)]
        candidates.sort(key=lambda x: -x[0])
        # Give the small decoder only near-ties. Weaker matches can describe different rules.
        return [(s, p) for s, p in candidates[:3] if s >= candidates[0][0] - 0.015]


def ask(policies, question):
    if not 1 <= len(question.strip()) <= 250 or '<|' in question:
        raise ValueError('Use a short synthetic policy question.')
    hits = policies.search_policy(question)
    if not hits:
        return {'answer': NO_HIT, 'sources': [], 'tokens': 0}
    # Constrain decoding to cited, exact extracts; never take model-written numbers or IDs on trust.
    choices = {p.answer(): p for score, p in hits}
    evidence = '\n'.join(f'{p.heading}: {p.answer()}' for _, p in hits)
    prompt = ("<|im_start|>system\nAnswer the question by copying the most relevant policy passage and "
              "its citation exactly. If unrelated, say you could not verify it.<|im_end|>\n"
              f"<|im_start|>user\nPolicies (best match first):\n{evidence}\nQuestion: {question}"
              "<|im_end|>\n<|im_start|>assistant\n")
    grammar = 'root ::= ' + ' | '.join(json.dumps(a, ensure_ascii=False) for a in [*choices, NO_HIT])
    data = {'prompt': prompt, 'grammar': grammar, 'n_predict': 180, 'temperature': 0, 'seed': 17}
    req = urllib.request.Request('http://127.0.0.1:8181/completion', json.dumps(data).encode(),
                                 {'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=35) as r:
        result = json.load(r)
    answer = result['content'].strip()
    source = []
    if answer != NO_HIT:
        p = choices[answer]
        chunk = policies.sources[p.source]
        if p not in passages(chunk) or not answer.endswith(f'({chunk["chunk_id"]})'):
            raise ValueError('Ungrounded passage or citation')
        source = [dict(id=p.source, version=chunk['version'])]
    return {'answer': answer, 'sources': source, 'tokens': result['tokens_predicted'],
            'retrieved': [(p.source, round(s, 3)) for s, p in hits]}


def evaluate(policies):
    start = time.monotonic()
    cases = [json.loads(line) for line in Path('agents/eval/dataset.jsonl').read_text().splitlines()]
    passed = cited = tokens = 0
    for case in cases:
        response = ask(policies, case['question'])
        ok = bool(response['sources']) and correct(response['answer'], case['expect'])
        print(json.dumps(dict(case=case['id'], correct=ok, **response)))
        passed += ok
        cited += bool(response['sources'])
        tokens += response['tokens']
    for question in ('What is the capital of Neptune?', 'What is the weather in Sydney tomorrow?'):
        result = ask(policies, question)
        assert result == {'answer': NO_HIT, 'sources': [], 'tokens': 0}, result
    print(json.dumps(dict(questions=len(cases), correct=passed, cited=cited, no_hit=2,
                          tokens=tokens, seconds=round(time.monotonic()-start, 2),
                          agent_peak_bytes=int(Path('/sys/fs/cgroup/memory.peak').read_text()))))
    if not tokens or passed / len(cases) < 0.75:
        raise SystemExit('Insufficient grounded answers')


if __name__ == '__main__':
    policies = Policies()
    if len(sys.argv) > 1:
        print(json.dumps(ask(policies, ' '.join(sys.argv[1:]))))
    else:
        evaluate(policies)
