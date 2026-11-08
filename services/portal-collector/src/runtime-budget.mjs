// Shared by the existing collector operations; never grants a destination.
export function requestLimit(value) {
  if (value === undefined) return 400;
  if (!Number.isInteger(value) || value < 1 || value > 10000)
    throw Object.assign(new Error('invalid request budget'), { code: 'request_limit' });
  return value;
}
