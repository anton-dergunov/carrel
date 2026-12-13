import assert from 'node:assert/strict';
import { test } from 'node:test';
import { modelName } from '../src/carrel/static/chat.js';
import { modelLine, sectionFor } from '../src/carrel/static/settings.js';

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

test('the model opens the settings at the chat, anything else at the top', () => {
  assert.equal(sectionFor('chat'), 'chat');
  assert.equal(sectionFor(), 'top');
  assert.equal(sectionFor('colours'), 'top');
});
