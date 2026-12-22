import importlib.util, os, pathlib, plistlib, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
spec = importlib.util.spec_from_file_location("mac", HERE.parent / "mac.py")
m = sys.modules["mac"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def done(code=0, out=""):
    return subprocess.CompletedProcess([], code, out, "")


class Core(unittest.TestCase):
    def test_load_models_sorted_with_folder(self):
        ms = m.load_models(FIX)
        self.assertEqual([x["name"] for x in ms], ["a", "b"])
        self.assertEqual(ms[0]["folder"], FIX / "deployments/a/local-mac")

    def test_validate_rejects_duplicate_port_gateway_port_two_defaults_missing_watch_and_memory(self):
        base = {"serve": True, "memory_gb": 5, "health": "/health", "watch": ["deployments/a/"]}
        a = {**base, "name": "a", "port": 8688, "default": True}
        self.assertEqual(m.validate([a], FIX, 16), [])
        self.assertTrue(any("port" in e for e in m.validate([a, {**base, "name": "b", "port": 8688}], FIX, 16)))
        self.assertTrue(any("8687" in e for e in m.validate([{**a, "port": 8687}], FIX, 16)))
        self.assertTrue(any("default" in e for e in m.validate([a, {**a, "name": "b", "port": 8689}], FIX, 16)))
        self.assertTrue(any("default" in e for e in m.validate([{**a, "default": False}], FIX, 16)))
        self.assertTrue(any("watch" in e for e in m.validate([{**a, "watch": ["nope/"]}], FIX, 16)))
        self.assertTrue(any("memory" in e for e in m.validate([a], FIX, 4)))
        self.assertTrue(any("name" in e for e in m.validate([a, {**a, "port": 8689, "default": False}], FIX, 16)))
        self.assertEqual(m.validate([{**a, "serve": False, "default": False}], FIX, 16), [])  # nothing served

    def test_plist_values_and_no_secret(self):
        p = plistlib.loads(m.plist("com.custom-models.a", ["/x/mac.py", "run", "a"], Path("/l/server.log"), Path("/r")))
        self.assertEqual((p["KeepAlive"], p["ThrottleInterval"], p["ExitTimeOut"], p["RunAtLoad"]), (True, 10, 30, True))
        self.assertEqual(set(p["EnvironmentVariables"]), {"PATH"})
        self.assertIn("/opt/homebrew/bin", p["EnvironmentVariables"]["PATH"])
        self.assertEqual((p["ProgramArguments"], p["WorkingDirectory"]), (["/x/mac.py", "run", "a"], "/r"))
        self.assertEqual((p["StandardOutPath"], p["StandardErrorPath"]), ("/l/server.log", "/l/server.log"))

    def test_hooks_import_by_path(self):
        h = m.hooks(m.load_models(FIX)[0])
        self.assertTrue(all(callable(getattr(h, n)) for n in ("install", "command", "test")))

    def test_ctx_for(self):
        c = m.ctx_for(m.load_models(FIX)[1], Path("/r"))
        self.assertEqual((c.dir, c.port), (Path("/r/.local/b"), 9002))
        self.assertEqual(m.ctx_for(m.load_models(FIX)[1], Path("/r"), 9100).port, 9100)

    def test_require_deploy_clone_exits_2_elsewhere(self):
        with mock.patch.dict(os.environ, {"MAC_DEPLOY_DIR": "/nowhere"}), self.assertRaises(SystemExit) as e:
            m.require_deploy_clone()
        self.assertEqual(e.exception.code, 2)
        with mock.patch.dict(os.environ, {"MAC_DEPLOY_DIR": str(m.ROOT)}):
            m.require_deploy_clone()  # no exit

    def test_agent_stop_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "AGENTS", Path(d)), \
                mock.patch.object(m, "launchctl", return_value=done(113)) as lc:
            m.agent_stop("com.custom-models.a")
            m.agent_stop("com.custom-models.a")
        self.assertEqual({c.args[0] for c in lc.call_args_list}, {"print"})  # no bootout, no bootstrap

    def test_agent_start_skips_bootstrap_when_loaded(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "AGENTS", Path(d)), \
                mock.patch.object(m, "launchctl", return_value=done(0)) as lc:
            m.agent_start("com.custom-models.a", ["x"], Path(d) / "logs" / "a.log")
            self.assertTrue((Path(d) / "com.custom-models.a.plist").exists())
        self.assertEqual([c.args[0] for c in lc.call_args_list], ["print"])

    def test_agent_state_drops_the_env_block(self):
        out = "gui/501/x = {\n\tstate = running\n\tpid = 42\n\tenvironment = {\n\t\tLOCAL_API_KEY=secret\n\t}\n\tlast exit code = 0\n}"
        with mock.patch.object(m, "launchctl", return_value=done(0, out)):
            self.assertEqual(m.agent_state("x"), {"state": "running", "pid": "42", "last exit code": "0"})

    def test_wait_healthy(self):
        with mock.patch.object(m, "http_status", side_effect=[None, 503, 200]), mock.patch.object(m.time, "sleep"):
            self.assertTrue(m.wait_healthy(1, "/health", 60))
        with mock.patch.object(m, "http_status", return_value=None), mock.patch.object(m.time, "sleep"):
            self.assertFalse(m.wait_healthy(1, "/health", 0))

    def test_rotate_keeps_one_copy_and_empties_the_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = pathlib.Path(d) / "server.log"
            log.write_bytes(b"x" * 20)
            m.rotate(log, max_bytes=50)
            self.assertEqual(log.stat().st_size, 20)  # under the limit: no change
            m.rotate(log, max_bytes=10)
            self.assertEqual(log.stat().st_size, 0)
            self.assertEqual((pathlib.Path(d) / "server.log.1").read_bytes(), b"x" * 20)
            m.rotate(pathlib.Path(d) / "missing.log")  # no file: no error

    def test_run_execs_the_hook_command(self):
        with mock.patch.object(m, "ROOT", FIX), mock.patch.object(m.os, "execve") as ex:
            m.cmd_run("a", None)
        ex.assert_called_once_with("/bin/echo", ["/bin/echo", "9001"], {"PATH": "/bin"})


class Commands(unittest.TestCase):
    def test_check_key(self):
        self.assertIsNotNone(m.check_key(None))
        self.assertIsNotNone(m.check_key(""))
        self.assertIsNotNone(m.check_key("k" * 31))
        self.assertIsNone(m.check_key("k" * 32))

    def test_caddy_env_problems(self):
        text = "# c\n\nexport A=1\nB=\"x # y\"\nC=v # note\nD=   SECRETD # note\nE\nF G=SECRETF\nH=\n"
        p = m.caddy_env_problems(text)
        self.assertEqual([x.split(":")[0] for x in p], ["line 6", "line 7", "line 8"])
        self.assertIn("D", p[0])  # the key name is in the text
        self.assertNotIn("SECRET", " ".join(p))  # a key name and a reason, never a value

    def test_start_waits_for_health_and_fails_when_unhealthy(self):
        with mock.patch.object(m, "ROOT", FIX), mock.patch.object(m, "require_deploy_clone"), \
                mock.patch.object(m, "agent_start") as st, mock.patch.object(m, "wait_healthy", return_value=False) as wh:
            self.assertEqual(m.cmd_start("a"), 1)
        self.assertEqual(st.call_args.args[0], "com.custom-models.a")
        self.assertEqual(st.call_args.args[1][1:], ["run", "a"])
        wh.assert_called_once_with(9001, "/health", 5)
        with mock.patch.object(m, "ROOT", FIX), mock.patch.object(m, "require_deploy_clone"), \
                mock.patch.object(m, "agent_start"), mock.patch.object(m, "wait_healthy", return_value=True):
            self.assertEqual(m.cmd_start("a"), 0)

    def test_start_needs_the_deploy_clone(self):
        with mock.patch.dict(os.environ, {"MAC_DEPLOY_DIR": "/nowhere"}), mock.patch.object(m, "agent_start") as st, \
                self.assertRaises(SystemExit) as e:
            m.cmd_start("a")
        self.assertEqual(e.exception.code, 2)
        st.assert_not_called()

    def test_restart_starts_when_not_loaded(self):
        with mock.patch.object(m, "agent_loaded", return_value=False), mock.patch.object(m, "agent_start") as st, \
                mock.patch.object(m, "agent_restart") as rs, mock.patch.object(m, "wait_healthy", return_value=True):
            self.assertTrue(m.restart_model(m.load_models(FIX)[0]))
        st.assert_called_once()
        rs.assert_not_called()

    def test_status_never_prints_env_block(self):
        out = "x = {\n\tstate = running\n\tpid = 42\n\tenvironment = {\n\t\tLOCAL_API_KEY=secret\n\t}\n}"
        with mock.patch.object(m, "ROOT", FIX), mock.patch.object(m, "LOCAL", FIX / ".local"), \
                mock.patch.object(m, "launchctl", return_value=done(0, out)), \
                mock.patch.object(m, "http_status", return_value=200), mock.patch("builtins.print") as pr:
            m.cmd_status()
        text = "\n".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertNotIn("KEY=", text)
        self.assertNotIn("secret", text)
        self.assertIn("a: serve true, running, pid 42", text)
        self.assertIn("deployed-sha: none", text)


class GatewayConfig(unittest.TestCase):
    def test_caddyfile_routes_and_no_key(self):
        t = m.caddyfile([{"name": "stt-b", "port": 8688, "serve": True, "default": True},
                         {"name": "x", "port": 8690, "serve": False, "default": False}])
        for s in ("admin off", "persist_config off", "bind 127.0.0.1", ":8687", "{env.LOCAL_API_KEY}",
                  "handle_path /stt-b/*", "reverse_proxy 127.0.0.1:8688", "PUT, DELETE", "/stt-b/health"):
            self.assertIn(s, t)
        self.assertNotIn("{$LOCAL_API_KEY}", t)
        self.assertNotIn("8690", t)

    def test_caddyfile_without_served_models(self):
        self.assertIn("no model", m.caddyfile([{"name": "x", "port": 8690, "serve": False}]))

    def test_gateway_run_env_is_minimal(self):
        with mock.patch.object(m.os, "execve") as ex, mock.patch.object(m.shutil, "which", return_value="/b/caddy"), \
                mock.patch.dict(os.environ, {"LOCAL_API_KEY": "secret", "HF_TOKEN": "x"}):
            m.gateway_run()
        exe, argv, env = ex.call_args.args
        self.assertEqual(set(env), {"PATH", "HOME"})
        self.assertEqual(argv[argv.index("--envfile") + 1], str(m.ROOT / ".env"))
        self.assertEqual(argv[argv.index("--config") + 1], str(m.ROOT / ".local" / "Caddyfile"))

    def test_gateway_reload_writes_and_restarts(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "CADDYFILE", Path(d) / "Caddyfile"), \
                mock.patch.object(m, "agent_loaded", return_value=True), mock.patch.object(m, "agent_restart") as rs, \
                mock.patch.object(m, "wait_healthy", return_value=True) as wh:
            self.assertTrue(m.gateway_reload([{"name": "a", "port": 9001, "serve": True, "default": True}]))
            self.assertIn("127.0.0.1:9001", (Path(d) / "Caddyfile").read_text())
        rs.assert_called_once_with("com.custom-models.gateway")
        wh.assert_called_once_with(8687, "/gateway/health", 30)


class Tunnel(unittest.TestCase):
    def test_run_keeps_the_token_out_of_argv(self):
        with mock.patch.object(m.os, "execvpe") as ex, mock.patch.object(m.shutil, "which", return_value="/b/cloudflared"), \
                mock.patch.object(m, "rotate"), mock.patch.dict(os.environ, {"CLOUDFLARE_TUNNEL_TOKEN": "tok", "HF_TOKEN": "x"}):
            m.cmd_tunnel("run")
        exe, argv, env = ex.call_args.args
        self.assertEqual(argv, ["/b/cloudflared", "tunnel", "--no-autoupdate", "run"])
        self.assertEqual(env["TUNNEL_TOKEN"], "tok")
        self.assertNotIn("HF_TOKEN", env)

    def test_install_needs_the_token(self):
        env = {k: v for k, v in os.environ.items() if k != "CLOUDFLARE_TUNNEL_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(m, "require_deploy_clone"), \
                mock.patch.object(m.shutil, "which", return_value="/b/cloudflared"), \
                mock.patch.object(m, "agent_start") as st, mock.patch("builtins.print"):
            self.assertEqual(m.cmd_tunnel("install"), 2)
        st.assert_not_called()


if __name__ == "__main__":
    unittest.main()
