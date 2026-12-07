// k6 zero-downtime test (Phase 14): steady traffic WHILE `helm upgrade` replaces every web pod.
//   make load-k8s SCRIPT=rollout.js   (then, during the run: make app HELM_EXTRA=...)
//
// SPEC §4: "zero-downtime deploys on Kubernetes". Zero means zero: the threshold fails the run on a
// single failed request (any status that isn't 2xx/3xx, or a connection error).
//
// Shape: 20 virtual users for DURATION (default 3 min), each loading a list page and a product page
// with a short pause. Read-only, like load.js, so it can run against staging at any time.
import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, LIST_QUERIES, discoverProducts, params, pick } from "./lib.js";

export const options = {
  scenarios: {
    steady: {
      executor: "constant-vus",
      vus: 20,
      duration: __ENV.DURATION || "3m",
    },
  },
  thresholds: {
    http_req_failed: ["rate==0"], // not one failed request
  },
  summaryTrendStats: ["avg", "med", "p(95)", "p(99)", "max"],
};

export function setup() {
  return discoverProducts();
}

export default function (data) {
  const list = http.get(`${BASE_URL}${pick(LIST_QUERIES)}`, params("list"));
  check(list, { "list 200": (r) => r.status === 200 });
  const detail = http.get(`${BASE_URL}${pick(data.products)}`, params("detail"));
  check(detail, { "detail 200": (r) => r.status === 200 });
  sleep(0.2);
}
