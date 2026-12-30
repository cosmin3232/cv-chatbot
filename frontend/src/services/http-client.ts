export class HttpError extends Error {
  readonly status: number;
  /** The backend's visitor-facing explanation, when it sent one. */
  readonly detail: string | null;

  constructor(status: number, message: string, detail: string | null = null) {
    super(message);
    this.name = "HttpError";
    this.status = status;
    this.detail = detail;
  }
}

export async function readDetail(response: Response): Promise<string | null> {
  try {
    const body: unknown = await response.json();
    return typeof body === "object" && body !== null && "detail" in body && typeof body.detail === "string" ? body.detail : null;
  } catch {
    return null;
  }
}

/** JSON transport for backend services. Non-success responses reject the request. */
export async function postJson<TResponse>(
  url: string,
  body: unknown,
  options: { signal?: AbortSignal } = {},
): Promise<TResponse> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
    signal: options.signal,
  });

  if (!response.ok) {
    throw new HttpError(response.status, `Request failed (${response.status}).`, await readDetail(response));
  }

  return response.json() as Promise<TResponse>;
}
