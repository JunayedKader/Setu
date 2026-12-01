// Shared helpers for the k6 scripts (Phase 11). k6 runs JavaScript, not Node: no npm packages.
//
// BASE_URL: where the shop is. `make load*` runs k6 in a container on the Compose network and
// points it at nginx (http://nginx:8080). Every request sends `Host: localhost`, because Django's
// ALLOWED_HOSTS knows the shop as localhost, not as "nginx".
import http from "k6/http";
import { check } from "k6";
import { parseHTML } from "k6/html";

export const BASE_URL = __ENV.BASE_URL || "http://nginx:8080";
const HOST = __ENV.HOST_HEADER || "localhost";

export const params = (page) => ({ headers: { Host: HOST }, tags: { page } });

// Searches and filters a shopper would use on the product list (CAT-4, CAT-6): plain listing,
// full-text search, category, price range, in stock, every sort. Seed data has all of them.
export const LIST_QUERIES = [
  "/",
  "/?page=2",
  "/?q=shirt",
  "/?q=cotton+saree",
  "/?q=headphones",
  "/?category=fashion",
  "/?category=electronics&sort=price_asc",
  "/?min_price=500&max_price=3000",
  "/?in_stock=on",
  "/?sort=price_desc",
  "/?sort=newest&in_stock=on",
];

// Product pages found on the first list pages, once, in setup(); every virtual user reuses them.
export function discoverProducts() {
  const slugs = new Set();
  for (const path of ["/", "/?page=2", "/?page=3"]) {
    const res = http.get(`${BASE_URL}${path}`, params("setup"));
    check(res, { "setup list 200": (r) => r.status === 200 });
    parseHTML(res.body)
      .find('a[href^="/products/"]')
      .each((_, a) => slugs.add(a.getAttribute("href")));
  }
  const products = [...slugs];
  if (products.length === 0) {
    throw new Error("no product links found: is the shop seeded? (make seed)");
  }
  return { products };
}

export const pick = (list) => list[Math.floor(Math.random() * list.length)];
