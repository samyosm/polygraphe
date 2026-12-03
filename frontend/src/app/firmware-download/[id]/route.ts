import { operatorToken } from "@/lib/api/operator";
import { API_URL } from "@/lib/config";

/** Downloads a firmware image as the operator, e.g. to flash a board by cable for the first time. */
export async function GET(
  _request: Request,
  ctx: RouteContext<"/firmware-download/[id]">,
) {
  const token = await operatorToken();
  if (!token)
    return Response.json({ detail: "Operator mode required" }, { status: 401 });

  const { id } = await ctx.params;
  const response = await fetch(
    `${API_URL}/firmware/${encodeURIComponent(id)}/download`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    },
  );
  if (!response.ok)
    return new Response(response.body, { status: response.status });
  return new Response(response.body, {
    headers: {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": `attachment; filename="firmware-${id.slice(0, 12)}.bin"`,
    },
  });
}
