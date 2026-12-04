import assert from 'node:assert/strict';
import { test } from 'node:test';

import { normTitle, paperNamed, sourceKind } from '../src/carrel/static/library-edits.js';

test('what the Add box holds', () => {
  assert.equal(sourceKind(''), '');
  assert.equal(sourceKind('   '), '');
  assert.equal(sourceKind('2305.18290'), 'arxiv');
  assert.equal(sourceKind('https://arxiv.org/abs/2305.18290v3'), 'arxiv');
  assert.equal(sourceKind('https://distill.pub/2017/momentum/'), 'web');
  assert.equal(sourceKind('direct preference optimization'), 'title');
  assert.equal(sourceKind('Llama 2: Open Foundation'), 'title');
});

test('titles compare as the engine compares them', () => {
  assert.equal(normTitle('Direct Preference Optimization: Your Language Model is Secretly a Reward Model'), 'direct preference optimization your language model is secretly a reward model');
  assert.equal(normTitle('  Wide & Deep. A Test-Paper! '), 'wide deep a test paper');
  assert.equal(normTitle(undefined), '');
});

test('a library paper named by its id, or by its whole title', () => {
  const papers = [
    { pdf: 'a.pdf', arxiv: '2305.18290', title: 'Direct Preference Optimization: Your Language Model is Secretly a Reward Model' },
    { pdf: 'b.pdf', title: 'Wide & Deep: A Test Paper' },
  ];
  assert.equal(paperNamed(papers, 'https://arxiv.org/abs/2305.18290')?.pdf, 'a.pdf');
  assert.equal(paperNamed(papers, 'wide & deep a test paper')?.pdf, 'b.pdf');
  assert.equal(paperNamed(papers, 'direct preference optimization your language model is secretly a reward model')?.pdf, 'a.pdf');
  assert.equal(paperNamed(papers, 'direct preference optimization'), null); // part of a title: arXiv is asked
  assert.equal(paperNamed(papers, '2401.00001'), null);
  assert.equal(paperNamed(papers, ''), null);
});
