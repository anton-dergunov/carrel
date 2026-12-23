import assert from 'node:assert/strict';
import { test } from 'node:test';
import { modelName } from '../src/carrel/static/chat.js';
import { modelLine, modelRows, sectionFor } from '../src/carrel/static/settings.js';

test('the sheet says when this chat runs otherwise than new chats will start', () => {
  const name = ({ model, effort }) => [modelName(model), effort].filter(Boolean).join(' · ');
  const on = (model, effort = null) => ({ model, effort });
  assert.equal(modelLine(on('haiku'), on('opus'), name), 'This chat stays on Haiku; the next one starts on Opus.');
  assert.equal(modelLine(on('opus', 'high'), on('opus', 'low'), name), 'This chat stays on Opus · high; the next one starts on Opus · low.');
  assert.equal(modelLine(on('opus', 'high'), on('opus'), name), 'This chat stays on Opus · high; the next one starts on Opus.');
  assert.equal(modelLine(on('opus', 'high'), on('opus', 'high'), name), '');
  assert.equal(modelLine(on('opus'), { model: 'opus' }, name), '');
  assert.equal(modelLine(null, on('opus'), name), '');
  assert.equal(modelLine(on('opus'), on(null), name), '');
});

test('the same version under another name is the same model, and an updated name is not', () => {
  const name = ({ model, exact }) => modelName(exact ?? model);
  const on = (model, exact) => ({ model, exact, effort: null });
  assert.equal(modelLine(on('default', 'claude-opus-5-6'), on('opus', 'claude-opus-5-6'), name), '');
  assert.equal(
    modelLine(on('opus', 'claude-opus-5-5'), on('opus', 'claude-opus-5-6'), name),
    'This chat stays on Opus 5.5; the next one starts on Opus 5.6.',
  );
});

test('the older versions are folded, unless one is chosen', () => {
  const models = [{ id: 'opus' }, { id: 'claude-opus-5-5', older: true }, { id: 'haiku' }];
  const ids = (chosen, more) => modelRows(models, chosen, more).rows.map((m) => m.id);
  assert.deepEqual(ids('opus', false), ['opus', 'haiku']);
  assert.deepEqual(ids('opus', true), ['opus', 'haiku', 'claude-opus-5-5']);
  assert.deepEqual(ids('claude-opus-5-5', false), ['opus', 'haiku', 'claude-opus-5-5']);
  assert.equal(modelRows([{ id: 'opus' }], 'opus', true).folds, false);
});

test('the model opens the settings at the chat, anything else at the top', () => {
  assert.equal(sectionFor('chat'), 'chat');
  assert.equal(sectionFor(), 'top');
  assert.equal(sectionFor('colours'), 'top');
});
