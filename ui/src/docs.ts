// The REST API page (api.html): Swagger UI for 1 model at a time. api/index.json and api/<id>.json come from
// scripts/ui-deploy.py (the api_docs Terraform output of each deployment, infra/modules/api-docs).
import SwaggerUIBundle from "swagger-ui-dist/swagger-ui-es-bundle.js";
import "swagger-ui-dist/swagger-ui.css";
import { getApiKey } from "./config";

type Entry = { name: string; url: string };

const pick = document.getElementById("pick") as HTMLSelectElement;
const note = document.getElementById("note") as HTMLSpanElement;

function show(url: string) {
  const ui = SwaggerUIBundle({
    url,
    dom_id: "#swagger",
    // The key of the test UI header (this browser) fills Authorize, so "Try it out" works at once.
    onComplete: () => {
      const key = getApiKey();
      if (key) ui.preauthorizeApiKey("api_key", key);
    },
  });
}

fetch("api/index.json", { cache: "no-store" })
  .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`api/index.json: HTTP ${r.status}. Run scripts/ui-deploy.py.`))))
  .then(({ urls }: { urls: Entry[] }) => {
    if (!urls.length) throw new Error("No API documents. Apply a deployment with an api_docs output, then run scripts/ui-deploy.py.");
    const wanted = new URLSearchParams(location.search).get("api");
    for (const u of urls) pick.add(new Option(u.name, u.url, false, u.url === `api/${wanted}.json`));
    pick.onchange = () => {
      history.replaceState(null, "", `?api=${pick.value.slice(4, -5)}`); // api/<id>.json -> <id>
      show(pick.value);
    };
    show(pick.value);
  })
  .catch((e: Error) => (note.textContent = e.message));
