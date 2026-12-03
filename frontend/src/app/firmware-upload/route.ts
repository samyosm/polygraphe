import { operatorToken } from "@/lib/api/operator";
import { API_URL } from "@/lib/config";

/**
 * Uploads a firmware image (the raw bytes of PlatformIO's firmware.bin as the request body) to
 * the processing server, as the operator. The browser cannot do it directly: the operator's
 * session is in an httpOnly cookie that only the server reads.
 */
export async function POST(request: Request) {
  const token = await operatorToken();
  if (!token)
    return Response.json({ detail: "Operator mode required" }, { status: 401 });

  const incoming = new URL(request.url).searchParams;
  const query = new URLSearchParams();
  for (const key of ["version", "name"]) {
    const value = incoming.get(key);
    if (value) query.set(key, value);
  }
  const response = await fetch(`${API_URL}/firmware?${query}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/octet-stream",
    },
    body: await request.arrayBuffer(),
    cache: "no-store",
  });
  return new Response(response.body, {
    status: response.status,
    headers: {
      "Content-Type":
        response.headers.get("content-type") ?? "application/json",
    },
  });
}
