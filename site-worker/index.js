// The Worker's entry for `wrangler deploy`. worker.js also exports its helpers (the tests use them); this file
// exports only the request handler, which is all Cloudflare's runtime accepts from a Worker's main module.
import worker from "./worker.js";

export default worker;
