import { subscribe } from "node:diagnostics_channel";

const feeds = new Set();
let stopping = false;

function finish(response) {
  if (response.destroyed || response.writableEnded) return;
  if (response.headersSent) response.end();
  else response.destroy();
}

subscribe("http.server.request.start", ({ request, response }) => {
  if (request.method !== "GET" || !/^\/api\/(monitor|ticker)\/stream(?:\?|$)/.test(request.url)) return;
  if (stopping) {
    setImmediate(finish, response);
    return;
  }
  feeds.add(response);
  response.once("close", () => feeds.delete(response));
});

function closeFeeds() {
  stopping = true;
  for (const response of feeds) finish(response);
}

process.on("SIGTERM", closeFeeds);
process.on("SIGINT", closeFeeds);
