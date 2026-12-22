#!/bin/bash
# Job-started hook of the runner (ACTIONS_RUNNER_HOOK_JOB_STARTED, set by `mac.py runner register`).
# The runner runs only .sh hooks (as /bin/bash -e), so this 1 line hands over to Python. A non-zero exit
# fails the job before its first step. The checks: guard_problems in local-mac/mac.py.
exec python3 "$(dirname "$0")/../mac.py" runner guard
