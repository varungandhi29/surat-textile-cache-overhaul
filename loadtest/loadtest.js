import http from "k6/http";
import { check, sleep } from "k6";

const BASE = __ENV.BASE_URL || "http://127.0.0.1:8780";

export const options = {
  stages: [
    { duration: "4s", target: 20 },
    { duration: "10s", target: 20 },
    { duration: "2s", target: 0 },
  ],
  thresholds: {
    http_req_failed: ["rate<0.01"],
  },
};

export default function () {
  const roll = Math.random();
  let res;
  if (roll < 0.45) {
    res = http.get(`${BASE}/api/v1/dashboard/summary`);
  } else if (roll < 0.68) {
    res = http.get(`${BASE}/api/v1/looms?status=running`);
  } else if (roll < 0.86) {
    res = http.get(`${BASE}/api/v1/inventory/batches?fabric_type=georgette&stage=dyeing&limit=50`);
  } else if (roll < 0.98) {
    res = http.get(`${BASE}/api/v1/orders/summary`);
  } else {
    // Realistic ~2% live mutation traffic triggering post-commit tag invalidation & audit log writes
    const loomId = Math.floor(Math.random() * 120) + 1;
    res = http.patch(
      `${BASE}/api/v1/looms/${loomId}`,
      JSON.stringify({ efficiency_pct: Number((80 + Math.random() * 15).toFixed(1)) }),
      {
        headers: {
          "Content-Type": "application/json",
          "X-Actor": "shift_supervisor_a",
          "X-Role": "supervisor",
        },
      }
    );
  }
  check(res, { "status is 200": (r) => r.status === 200 });
  sleep(0.05);
}
