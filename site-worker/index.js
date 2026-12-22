// The Worker's entry for `wrangler deploy`. worker.js also exports its helpers (the tests use them); this file exports
// only what Cloudflare's runtime accepts from a Worker's main module: the request handler, and the class of the rooms
// people play together in, which the binding and the migration in wrangler.toml name.
import worker from "./worker.js";

export { Room } from "./room.js";
export default worker;
