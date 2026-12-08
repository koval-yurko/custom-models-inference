"""Every route of the engine is in the API document (Swagger UI).

The document (infra/modules/api-docs) lists only what the deployment main.tf declares: spec.routes and health_route
(gateway routes) and api_docs.modal_paths (routes that only Modal serves, for example the WebSocket /v1/listen). It
takes the operations from the contract files in api_docs.contracts. A route that the engine serves but main.tf does
not declare is missing from the document without an error, so this test compares the app with main.tf.
"""
import re
import unittest
from pathlib import Path

try:
    from fastapi.routing import APIRoute, APIWebSocketRoute
except ImportError:  # check.py runs without FastAPI
    APIRoute = None

ROOT = Path(__file__).resolve().parents[5]
MAIN_TF = ROOT / "deployments/stt-b-whisper-turbo-fastapi/main.tf"
INTERNAL = {"/ping"}  # the Runpod health probe, not a client route


def tf_list(text, name):
    m = re.search(rf"^\s*{name}\s*=\s*\[([^\]]*)\]", text, re.M)
    return re.findall(r'"([^"]+)"', m.group(1)) if m else []


def contract_paths(names):
    paths = set()
    for n in ["common", *names]:
        paths |= set(re.findall(r"^  (/\S+):\s*$", (ROOT / f"infra/api/{n}.yaml").read_text(), re.M))
    return paths


@unittest.skipIf(APIRoute is None, "needs fastapi")
class RoutesDocumentedTest(unittest.TestCase):
    def setUp(self):
        from whisper_engine.main import create_live_app
        app = create_live_app(lambda: None, "B")
        self.http = {r.path for r in app.routes if isinstance(r, APIRoute)} - INTERNAL
        self.ws = {r.path for r in app.routes if isinstance(r, APIWebSocketRoute)}
        tf = MAIN_TF.read_text()
        self.gateway = set(tf_list(tf, "routes")) | set(re.findall(r'health_route\s*=\s*"([^"]+)"', tf))
        self.modal = set(tf_list(tf, "modal_paths"))
        self.documented = contract_paths(tf_list(tf, "contracts"))

    def test_http_routes_are_gateway_routes(self):
        self.assertEqual(self.http - self.gateway, set(), "add the route to spec.routes in main.tf")

    def test_websocket_routes_are_modal_paths(self):
        self.assertEqual(self.ws - self.modal, set(), "add the route to api_docs.modal_paths in main.tf")

    def test_every_route_has_a_contract(self):
        self.assertEqual((self.http | self.ws) - self.documented, set(),
                         "add the operation to a contract in infra/api/ and to api_docs.contracts in main.tf")


if __name__ == "__main__":
    unittest.main()
