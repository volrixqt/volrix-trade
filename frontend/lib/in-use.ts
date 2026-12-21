import { ApiError } from "./api";

export function needsForce(error: unknown): error is ApiError {
  if (!(error instanceof ApiError) || error.status !== 409) return false;
  const data = error.data as { force?: unknown } | null;
  return data?.force === true;
}
