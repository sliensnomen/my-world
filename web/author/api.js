let session, token;
export async function api(path, data, signal) {
  const headers = {};
  if (session) headers["X-World-Session"] = session;
  if (data) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = "Bearer " + token;
  const response = await fetch("/api/" + path, {
    headers,
    signal,
    method: data ? "POST" : "GET",
    body: data ? JSON.stringify(data) : undefined,
    cache: "no-store",
  });
  const json = await response.json();
  if (response.status === 401) {
    token = prompt("本机服务需要写入令牌。输入后请重新保存。") || "";
  }
  if (!response.ok)
    throw Object.assign(new Error(json.error || response.statusText), {
      status: response.status,
      ...json,
    });
  if (path === "health") session = json.session;
  return json;
}
export const read = (id) => api("author/cards/" + encodeURIComponent(id));
