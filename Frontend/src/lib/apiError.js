const GENERIC = 'Something went wrong. Please try again.';

// Reasons the ML service gives that need rewording for the page
const KNOWN_REASONS = [
  [/is already training/i, 'This model is already training.'],
  [/no best model designated/i, 'This field has no best model yet. Click "Evaluate" first.'],
  [/has no trained version/i, 'This model has not been trained yet. Train it first.'],
];

// An error whose message can be shown to the user
class ApiError extends Error {}

const getReason = (status, detail) => {
  if (status === 401) return 'Your session has expired. Please log in again.';
  if (status === 403) return 'You do not have permission to do this.';

  if (Array.isArray(detail)) {
    const names = detail.map(e => String(e.loc?.at(-1) ?? 'form').replaceAll('_', ' '));
    return `Check these values: ${[...new Set(names)].join(', ')}.`;
  }

  const text = typeof detail === 'string' ? detail : detail?.message;
  if (!text) return GENERIC;
  const known = KNOWN_REASONS.find(([pattern]) => pattern.test(text));
  if (known) return known[1];
  // Server errors carry internal details, which are only useful in the console
  return status >= 500 ? GENERIC : text;
};

// Turn a failed response into an error. The status and raw reason go to the console.
export async function toApiError(response) {
  const { detail } = (await response.json().catch(() => null)) ?? {};
  console.error(`Request failed: HTTP ${response.status} ${response.url}`, detail);
  return new ApiError(getReason(response.status, detail));
}

// Text that is safe to show for any caught error
export function getUserMessage(err) {
  if (err instanceof ApiError) return err.message;
  // fetch() rejects with a TypeError when there is no connection
  if (err instanceof TypeError && /fetch|network|load failed/i.test(err.message)) {
    return 'Could not reach the server. Please try again.';
  }
  return GENERIC;
}
