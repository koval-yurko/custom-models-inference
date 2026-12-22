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

    def test_real_model_json_files_are_valid(self):
        models = m.load_models(m.ROOT)
        self.assertTrue(models)
        self.assertEqual(m.validate(models, m.ROOT, 16), [])
        for x in models:
            self.assertEqual(x["folder"].name, "local-mac")
            m.hooks(x)  # has install, command and test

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


class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = (m.ROOT / m.WORKFLOW).read_text()

    def test_workflow_paths_match_watch_lists(self):
        self.assertEqual(sorted(m.workflow_paths(self.text)), m.expected_paths(m.load_models(m.ROOT)))

    def test_workflow_is_safe(self):
        for bad in ("pull_request", "secrets.", "actions/checkout"):
            self.assertNotIn(bad, self.text)
        for good in ("branches: [master]", "workflow_dispatch", "cancel-in-progress: false", "contents: read",
                     "[self-hosted, macOS, ARM64, local-mac]", 'deploy "$GITHUB_SHA"'):
            self.assertIn(good, self.text)

    def test_workflow_paths_parser(self):
        text = 'on:\n  push:\n    paths:\n      - "a/**"\n      - "b.yml"\n  workflow_dispatch:\n'
        self.assertEqual(m.workflow_paths(text), ["a/**", "b.yml"])
        self.assertEqual(m.workflow_paths("on: push\n"), [])
        self.assertEqual(m.expected_paths([{"watch": ["x/", "y"]}]), [m.WORKFLOW, "local-mac/**", "x/**", "y/**"])


class Runner(unittest.TestCase):
    GOOD = {"GITHUB_REPOSITORY": "koval-yurko/custom-models-inference", "GITHUB_REF": "refs/heads/master",
            "GITHUB_WORKFLOW_REF": "koval-yurko/custom-models-inference/.github/workflows/local-mac.yml@refs/heads/master",
            "GITHUB_EVENT_NAME": "push", "GITHUB_ACTOR": "koval-yurko", "GITHUB_TRIGGERING_ACTOR": "koval-yurko"}

    def test_install_writes_the_runner_plist(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "RUNNER_DIR", Path(d) / "runner"), \
                mock.patch.object(m, "AGENTS", Path(d) / "agents"), mock.patch.object(m, "require_deploy_clone"), \
                mock.patch.object(m, "RUNNER_LOG", Path(d) / "runner.log"), \
                mock.patch.object(m, "launchctl", side_effect=[done(113), done(0)]), mock.patch("builtins.print"):
            (Path(d) / "runner").mkdir()
            (Path(d) / "runner" / ".runner").write_text("{}")
            (Path(d) / "runner" / "runsvc.sh").write_text("")
            self.assertEqual(m.cmd_runner("install"), 0)
            p = plistlib.loads((Path(d) / "agents" / "com.custom-models.runner.plist").read_bytes())
        self.assertEqual(p["ProgramArguments"], [f"{d}/runner/runsvc.sh"])
        self.assertEqual(p["WorkingDirectory"], f"{d}/runner")
        self.assertEqual(p["EnvironmentVariables"]["ACTIONS_RUNNER_SVC"], "1")

    def test_runner_folder_is_nested_and_ignored(self):
        self.assertEqual(m.RUNNER_DIR, m.ROOT / "local-mac" / "actions-runner" / "runner")
        self.assertIn("local-mac/actions-runner/runner/", (m.ROOT / ".gitignore").read_text().splitlines())

    def test_install_needs_registration(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "RUNNER_DIR", Path(d)), \
                mock.patch.object(m, "require_deploy_clone"), mock.patch.object(m, "agent_start") as st, \
                mock.patch("builtins.print"):
            self.assertEqual(m.cmd_runner("install"), 2)
        st.assert_not_called()

    def test_guard_accepts_only_the_owner_deploy_workflow_on_master(self):
        self.assertEqual(m.guard_problems(self.GOOD), [])
        self.assertEqual(m.guard_problems({**self.GOOD, "GITHUB_EVENT_NAME": "workflow_dispatch"}), [])
        for k, v in (("GITHUB_REPOSITORY", "someone/fork"), ("GITHUB_REF", "refs/heads/x"),
                     ("GITHUB_WORKFLOW_REF", "koval-yurko/custom-models-inference/.github/workflows/evil.yml@refs/heads/master"),
                     ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_ACTOR", "other"), ("GITHUB_TRIGGERING_ACTOR", "other")):
            self.assertTrue(m.guard_problems({**self.GOOD, k: v}), k)
        self.assertTrue(m.guard_problems({}))

    def test_hook_runs_the_guard_like_the_runner(self):
        hook = m.ROOT / "local-mac" / "actions-runner" / "job-started.sh"
        env = {"PATH": os.environ["PATH"], "MAC_DEPLOY_DIR": "/nowhere"}
        ok = subprocess.run(["/bin/bash", "-e", str(hook)], env={**env, **self.GOOD}, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = subprocess.run(["/bin/bash", "-e", str(hook)], env={**env, **self.GOOD, "GITHUB_REF": "refs/heads/x"},
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("refused: not the master branch", bad.stderr)


class Deploy(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.git_calls, self.agent_calls = [], []
        self.loaded = set()
        self.dirty = ""
        self.hook_rc = {"install": 0, "test": 0}
        patches = [
            mock.patch.object(m, "ROOT", FIX), mock.patch.object(m, "require_deploy_clone"),
            mock.patch.object(m, "DEPLOYED", self.tmp / "deployed-sha"), mock.patch.object(m, "DEPLOY_LOG", self.tmp / "deploy.log"),
            mock.patch.object(m, "CADDYFILE", self.tmp / "Caddyfile"),
            mock.patch.object(m, "git", side_effect=self.fake_git),
            mock.patch.object(m, "agent_loaded", side_effect=lambda lb: lb.removeprefix(m.PREFIX) in self.loaded),
            mock.patch.object(m, "agent_stop", side_effect=lambda lb: self.agent_calls.append(("stop", lb))),
            mock.patch.object(m, "start_model", side_effect=lambda md: self.agent_calls.append(("start", md["name"])) or True),
            mock.patch.object(m, "restart_model", side_effect=lambda md: self.agent_calls.append(("restart", md["name"])) or True),
            mock.patch.object(m, "gateway_reload", side_effect=lambda ms: self.agent_calls.append(("gateway", "")) or True),
            mock.patch.object(m, "hooks", side_effect=lambda md: mock.Mock(
                install=lambda ctx: self.hook_rc["install"], test=lambda ctx: self.hook_rc["test"])),
            mock.patch.object(m, "exec_mac"), mock.patch.object(m, "health_code", return_value=None),
            mock.patch("builtins.print"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.exec_mac = m.exec_mac
        self.files = ""

    def fake_git(self, *args):
        self.git_calls.append(args)
        if args[0] == "status":
            return done(0, self.dirty)
        if args[0] == "diff":
            return done(0, self.files)
        if args[0] == "rev-parse":
            return done(0, "new\n")
        return done(0)

    def test_changed_models(self):
        ms = [{"name": "a", "serve": True, "watch": ["deployments/a/"], "folder": m.ROOT / "deployments/z/local-mac"}]
        self.assertEqual(m.changed_models(ms, ["deployments/a/x.py"], False), {"a"})
        self.assertEqual(m.changed_models(ms, ["deployments/z/local-mac/model.json"], False), {"a"})
        self.assertEqual(m.changed_models(ms, ["docs/x.md", "deployments/ab/x.py"], False), set())
        self.assertEqual(m.changed_models(ms, [], True), {"a"})

    def test_plan_starts_a_served_model_that_is_not_loaded(self):
        ms = [{"name": "a", "serve": True}, {"name": "b", "serve": False}, {"name": "c", "serve": True}]
        self.assertEqual(m.plan(ms, loaded={"b", "c"}, changed=set()), (["b"], ["a"], []))
        self.assertEqual(m.plan(ms, loaded={"a", "c"}, changed={"c"}), ([], [], ["c"]))

    def test_dirty_tree_stops_deploy(self):
        self.dirty = " M local-mac/mac.py\n"
        self.assertEqual(m.cmd_deploy("abc"), 1)
        self.assertEqual([c[0] for c in self.git_calls], ["status"])
        self.exec_mac.assert_not_called()

    def test_deploy_checks_out_and_execs_the_new_mac_py(self):
        (self.tmp / "deployed-sha").write_text("old\n")
        m.cmd_deploy("abc")
        self.assertIn(("checkout", "--detach", "abc"), self.git_calls)
        self.exec_mac.assert_called_once_with("apply", "new", "--from", "old")

    def test_memory_over_limit_fails_before_restart(self):
        with mock.patch.dict(os.environ, {"MAC_MEMORY_GB": "1"}):
            self.assertEqual(m.cmd_apply("new", "old", set(), False), 1)
        self.assertEqual(self.agent_calls, [])
        self.assertFalse((self.tmp / "deployed-sha").exists())

    def test_first_deploy_restarts_all_served(self):
        self.loaded = {"b"}
        self.assertEqual(m.cmd_apply("new", "", set(), False), 0)
        self.assertEqual(self.agent_calls, [("start", "a"), ("restart", "b"), ("gateway", "")])
        self.assertEqual((self.tmp / "deployed-sha").read_text(), "new\n")

    def test_only_changed_models_restart(self):
        self.loaded = {"a", "b", "gateway"}
        m.CADDYFILE.write_text(m.caddyfile(m.load_models(FIX)))
        self.files = "deployments/b/x.py\n"
        self.assertEqual(m.cmd_apply("new", "old", set(), False), 0)
        self.assertEqual(self.agent_calls, [("restart", "b")])  # same routes: no gateway restart

    def test_failed_test_hook_rolls_back_with_force(self):
        self.loaded = {"a", "b", "gateway"}
        self.files = "deployments/b/x.py\n"
        self.hook_rc["test"] = 1
        self.assertEqual(m.cmd_apply("new", "old", set(), False), 1)
        self.assertIn(("checkout", "--detach", "old"), self.git_calls)
        self.exec_mac.assert_called_once_with("apply", "old", "--from", "", "--force", "b", "--rollback")
        self.assertFalse((self.tmp / "deployed-sha").exists())

    def test_rollback_reconciles_only_forced_models(self):
        self.loaded = {"a", "b", "gateway"}
        (self.tmp / "deployed-sha").write_text("old\n")
        self.assertEqual(m.cmd_apply("old", "", {"b", "gone"}, True), 1)  # a roll back that passes still exits 1
        self.assertEqual(self.agent_calls, [("stop", "com.custom-models.gone"), ("restart", "b"), ("gateway", "")])
        self.assertEqual((self.tmp / "deployed-sha").read_text(), "old\n")

    def test_failed_rollback_keeps_deployed_sha(self):
        (self.tmp / "deployed-sha").write_text("old\n")
        self.hook_rc["install"] = 1
        self.assertEqual(m.cmd_apply("old", "", {"a"}, True), 1)
        self.assertEqual((self.tmp / "deployed-sha").read_text(), "old\n")
        self.exec_mac.assert_not_called()

    def test_failure_before_any_change_does_not_roll_back(self):
        self.loaded = {"a", "b", "gateway"}
        with mock.patch.dict(os.environ, {"MAC_MEMORY_GB": "1"}):
            self.assertEqual(m.cmd_apply("new", "old", set(), False), 1)
        self.assertIn(("checkout", "--detach", "old"), self.git_calls)
        self.exec_mac.assert_not_called()
        self.assertEqual(self.agent_calls, [])

    def test_hook_exit_is_a_failure(self):
        self.loaded = {"a", "b", "gateway"}
        self.files = "deployments/a/x.py\n"
        with mock.patch.object(m, "hooks", return_value=mock.Mock(install=mock.Mock(side_effect=SystemExit("no token")))):
            self.assertEqual(m.cmd_apply("new", "old", set(), False), 1)
        self.exec_mac.assert_not_called()  # install failed before any change


if __name__ == "__main__":
    unittest.main()
