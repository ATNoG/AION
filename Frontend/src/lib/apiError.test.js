// Run from the Frontend folder with: node --test
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getUserMessage, toApiError } from './apiError.js';

console.error = () => {};

const messageFor = async (status, body) => {
  const payload = typeof body === 'string' ? body : JSON.stringify(body);
  return getUserMessage(await toApiError(new Response(payload, { status })));
};

test('explains that a model is already training, even when sent as a 500', async () => {
  assert.equal(
    await messageFor(500, { detail: 'Failed to create training job: Model 1f-2a is already training' }),
    'This model is already training.',
  );
});

test('replaces API instructions with what to do on the page', async () => {
  assert.equal(
    await messageFor(422, { detail: "No best model designated for field 'x'. Run POST /performance/x/evaluate first." }),
    'This field has no best model yet. Click "Evaluate" first.',
  );
});

test('asks to train a best model that has no trained version', async () => {
  assert.equal(
    await messageFor(422, { detail: "Best model '1f' has no trained version. Train the model before monitoring." }),
    'This model has not been trained yet. Train it first.',
  );
});

test('shows the reason for a rejected request', async () => {
  assert.equal(await messageFor(400, { detail: 'Fields have no common event' }), 'Fields have no common event');
  assert.equal(await messageFor(400, { detail: { message: 'Invalid field names provided' } }), 'Invalid field names provided');
});

test('names the invalid values of a validation error', async () => {
  const detail = [
    { loc: ['body', 'name'], msg: "String should match pattern '^[a-zA-Z0-9_-]+$'" },
    { loc: ['body', 'config', 'hidden_size'], msg: 'Input should be greater than or equal to 4' },
  ];
  assert.equal(await messageFor(422, { detail }), 'Check these values: name, hidden size.');
});

test('hides internal details of server errors', async () => {
  const generic = 'Something went wrong. Please try again.';
  assert.equal(await messageFor(500, { detail: 'psycopg2.OperationalError: connection refused' }), generic);
  assert.equal(await messageFor(502, '<html>Bad Gateway</html>'), generic);
  assert.equal(await messageFor(404, {}), generic);
});

test('explains authentication and permission errors', async () => {
  assert.equal(await messageFor(401, { detail: 'Missing authorization token' }), 'Your session has expired. Please log in again.');
  assert.equal(await messageFor(403, { detail: 'Forbidden' }), 'You do not have permission to do this.');
});

test('explains that the server could not be reached', () => {
  assert.equal(getUserMessage(new TypeError('Failed to fetch')), 'Could not reach the server. Please try again.');
});

test('does not show unexpected code errors', () => {
  assert.equal(getUserMessage(new Error('x is undefined')), 'Something went wrong. Please try again.');
});
