// k6 smoke test (Phase 11): one user for 30 s. Does the shop answer at all, without errors?
// Run before a load test, and after every deploy. `make load-smoke`
//
// It fails (non-zero exit) on any failed request or a p95 over 1 s. Deliberately loose on time:
// it checks that things work, not how fast; that's load.js.
import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, LIST_QUERIES, discoverProducts, params, pick } from "./lib.js";

export const options = {
  vus: 1,
  duration: "30s",
  thresholds: {
    http_req_failed: ["rate==0"],
    http_req_duration: ["p(95)<1000"],
    checks: ["rate==1"],
  },
};

export const setup = discoverProducts;

export default function (data) {
  const health = http.get(`${BASE_URL}/healthz`, params("health"));
  check(health, { "healthz 200": (r) => r.status === 200 });

  const ready = http.get(`${BASE_URL}/readyz`, params("health"));
  check(ready, { "readyz 200": (r) => r.status === 200 });

  const list = http.get(`${BASE_URL}${pick(LIST_QUERIES)}`, params("list"));
  check(list, {
    "list 200": (r) => r.status === 200,
    "list has a CSP": (r) => (r.headers["Content-Security-Policy"] || "").includes("script-src 'self'"),
    "list has a request ID": (r) => (r.headers["X-Request-Id"] || "").length === 32,
  });

  const detail = http.get(`${BASE_URL}${pick(data.products)}`, params("detail"));
  check(detail, { "detail 200": (r) => r.status === 200 });

  const cart = http.get(`${BASE_URL}/cart/`, params("cart"));
  check(cart, { "cart 200": (r) => r.status === 200 });

  sleep(1);
}
