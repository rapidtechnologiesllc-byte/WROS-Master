// #678: a large upload's pieces go to the backend's own /api/v1/uploads/parts whatever the upload's path, and every
// failed save says why on screen.
import { REQUEST_FAILED_EVENT, getApiBaseUrl, sendForm } from "./client";

const ok = () => Promise.resolve(new Response("{}", { status: 200 }));
const shown = [];
const listen = (event) => shown.push(event.detail.message);
const realRequest = global.Request;

beforeEach(() => {
  global.fetch = jest.fn(ok);
  shown.length = 0;
  window.addEventListener(REQUEST_FAILED_EVENT, listen);
});

afterEach(() => {
  window.removeEventListener(REQUEST_FAILED_EVENT, listen);
  global.Request = realRequest;
});

test("a large resume upload sends its pieces to /api/v1/uploads/parts, not under the resume path", async () => {
  global.crypto = global.crypto || require("crypto").webcrypto;
  // jsdom cannot encode a FormData body: stand in for the browser's encoder
  global.Request = class {
    constructor() { this.headers = new Headers({ "content-type": "multipart/form-data; boundary=x" }); }
    blob() { return Promise.resolve(new Blob([new Uint8Array(1200 * 1024)])); }
  };
  const form = new FormData();
  form.append("file", new Blob([new Uint8Array(1200 * 1024)]), "cv.pdf");
  await sendForm("http://localhost:8080/documents/upload/resume?candidate_id=C1",
                 { method: "POST", headers: { Authorization: "Bearer t" }, body: form });
  const urls = global.fetch.mock.calls.map(([url]) => url);
  const pieces = urls.filter((u) => u.includes("uploads/parts"));
  expect(pieces.length).toBeGreaterThan(1);
  pieces.forEach((u) => expect(u.startsWith(`${getApiBaseUrl()}/api/v1/uploads/parts?`)).toBe(true));
  expect(urls[urls.length - 1]).toBe("http://localhost:8080/documents/upload/resume?candidate_id=C1");
});

test("a failed save says why on the page", async () => {
  global.fetch = jest.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "File too large" }),
                                                             { status: 413 })));
  const response = await sendForm("http://x/api/v1/things", { method: "POST", body: "{}" });
  expect(response.status).toBe(413);
  expect(shown).toEqual(["Not saved: File too large"]);
});

test("a read that finds nothing stays quiet, and an expired sign-in is left to the redirect", async () => {
  global.fetch = jest.fn(() => Promise.resolve(new Response("{}", { status: 404 })));
  await sendForm("http://x/api/v1/optional", { method: "GET" });
  global.fetch = jest.fn(() => Promise.resolve(new Response("{}", { status: 401 })));
  await sendForm("http://x/api/v1/things", { method: "POST" });
  expect(shown).toEqual([]);
});

test("an unreachable server is announced and still fails the call", async () => {
  global.fetch = jest.fn(() => Promise.reject(new Error("offline")));
  await expect(sendForm("http://x/api/v1/things", { method: "DELETE" })).rejects.toThrow("offline");
  expect(shown[0]).toContain("could not be reached");
});
