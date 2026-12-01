// k6 load test (Phase 11): SPEC §4 performance target.
//   "p95 < 300 ms for product list/detail at 50 concurrent users"
// `make load` (after `make perf-up`); results go in docs/perf.md.
//
// Shape: ramp up to 50 virtual users over 1 min, hold 50 for 3 min, ramp down over 30 s. Each user
// browses like a shopper: a list page (search, filter or sort), then 1–3 product pages, with a
// think time of 0.5–1.5 s between pages. Read-only: no carts, orders or logins, so the run can
// be repeated on the same data and it never trips a rate limit.
//
// Pass/fail (thresholds): p95 under 300 ms for list and for detail pages, each on its own; under
// 1% failed requests. k6 exits non-zero if any threshold fails.
//
// Alternative not taken: a fixed request rate (constant-arrival-rate). SPEC states the target
// in concurrent users, so the test does too.
import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, LIST_QUERIES, discoverProducts, params, pick } from "./lib.js";

export const options = {
  scenarios: {
    browse: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: "1m", target: 50 },
        { duration: "3m", target: 50 },
        { duration: "30s", target: 0 },
      ],
      gracefulRampDown: "10s",
    },
  },
  thresholds: {
    "http_req_duration{page:list}": ["p(95)<300"],
    "http_req_duration{page:detail}": ["p(95)<300"],
    http_req_failed: ["rate<0.01"],
  },
  // p99 and max too, so the record shows the tail, not just the target.
  summaryTrendStats: ["avg", "med", "p(90)", "p(95)", "p(99)", "max"],
};

export const setup = discoverProducts;

const think = () => sleep(0.5 + Math.random());

export default function (data) {
  const list = http.get(`${BASE_URL}${pick(LIST_QUERIES)}`, params("list"));
  check(list, { "list 200": (r) => r.status === 200 });
  think();

  const pages = 1 + Math.floor(Math.random() * 3);
  for (let i = 0; i < pages; i++) {
    const detail = http.get(`${BASE_URL}${pick(data.products)}`, params("detail"));
    check(detail, { "detail 200": (r) => r.status === 200 });
    think();
  }
}
