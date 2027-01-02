// k6 autoscaling test (Phase 16): does the HPA add web pods under load, and remove them again?
//   make load-k8s SCRIPT=scale.js      (watch it: kubectl -n staging get hpa setu-web --watch)
//
// Shape, about 13 min: a quiet minute, 4 busy minutes, then 7 quiet ones. The quiet end is long on purpose: the HPA
// waits 5 minutes before it removes a pod, and visitors must not notice that either.
//
// Pass/fail: not one failed request, while pods are added AND while they are removed. No limit on the response time: the
// test pushes the shop past what two pods can do, so pages get slow until the new pods help.
// load.js measures the speed target.
import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, LIST_QUERIES, discoverProducts, params, pick } from "./lib.js";

const USERS = Number(__ENV.USERS || 40);

export const options = {
  scenarios: {
    wave: {
      executor: "ramping-vus",
      startVUs: 1,
      stages: [
        { duration: "1m", target: 1 },
        { duration: "30s", target: USERS },
        { duration: "4m", target: USERS },
        { duration: "30s", target: 1 },
        { duration: "7m", target: 1 },
      ],
      gracefulRampDown: "30s",
    },
  },
  thresholds: {
    http_req_failed: ["rate==0"],
  },
  summaryTrendStats: ["avg", "med", "p(95)", "p(99)", "max"],
};

export const setup = discoverProducts;

export default function (data) {
  const list = http.get(`${BASE_URL}${pick(LIST_QUERIES)}`, params("list"));
  check(list, { "list 200": (r) => r.status === 200 });
  const detail = http.get(`${BASE_URL}${pick(data.products)}`, params("detail"));
  check(detail, { "detail 200": (r) => r.status === 200 });
  sleep(0.5);
}
