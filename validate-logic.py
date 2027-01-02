#!/usr/bin/env python3
import ast
import concurrent.futures
import configparser
import contextlib
import ctypes
import difflib
import fcntl
import http.server
import io
import json
import os
import re
import secrets
import select
import shlex
import signal
import socket
import stat
import subprocess
import sys
import shutil
import tarfile
import tempfile
import textwrap
import threading
import time
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------------------
# Checks that cannot run on every machine.
#
# A check that is missing something it needs skips with a line starting with
# ℹ️ rather than failing, enabling the checks to execute on any machine. Each
# skip goes through skip() under a distinct name. In CI, a skip counts as an
# error unless DITANA_EXPECTED_SKIPS names it, ensuring that what CI verifies
# cannot diminish without notice. An expected skip that fails to occur is also
# an error in CI, so that the list keeps no stale entry.
# ---------------------------------------------------------------------------

EXPECTED_SKIPS = 'DITANA_EXPECTED_SKIPS'

# Skips determined by another hook and communicated via
# validate-logic.py --skip: a run of the checks cannot tell whether
# they occurred.
SKIPS_DECIDED_ELSEWHERE = ('kdlfmt',)

# The names with which skip() was invoked during this run of the checks.
skipped_names = set()


def in_ci():
    """Whether the checks run in CI: CI is set, as GitHub Actions sets it to true, and neither empty nor false nor 0.

    Neither the case of the letters nor blanks around the value count.
    """
    return os.environ.get('CI', '').strip().lower() not in ('', 'false', '0')


def skip(name, message, out_errors, skipped=skipped_names):
    """Reports that a check does not run here: MESSAGE says what is missing and what is skipped, NAME names the skip.

    Outside CI it prints an ℹ️ line, and the checks go on. In CI it is an
    error, unless NAME is one of the names, separated by blanks, in
    DITANA_EXPECTED_SKIPS. The checks of the NoExtract patterns against the
    repositories used to skip in CI without anybody noticing: the runner had
    no pacman and no fakeroot, and nobody reads the ℹ️ lines of a run that
    passes. A workflow names the skips that its container cannot avoid, and
    any other one fails the run.

    Whatever it makes of the skip, NAME goes into SKIPPED, by default the
    names of this run, which stale_expected_skips() compares with
    DITANA_EXPECTED_SKIPS once all checks are done.
    """
    skipped.add(name)
    if not in_ci():
        print(f"ℹ️  {message} (skip {name})")
    elif name in os.environ.get(EXPECTED_SKIPS, '').split():
        print(f"ℹ️  {message} (skip {name}, which {EXPECTED_SKIPS} expects)")
    else:
        out_errors.append(f"❌ {message} In CI a skip is an error unless {EXPECTED_SKIPS} names it: {name}.")


def skip_command(argv):
    """validate-logic.py --skip NAME MESSAGE: skip() for a check outside this script, as an exit status.

    Returns 1 where skip() makes the skip an error and 0 where it lets it
    pass. Any other arguments end in the usage and 2, a mistyped switch and
    an argument too many included, so that a caller who gets the call wrong
    fails rather than passing as a skip. The skip belongs to the hook that
    calls the command, not to a run of the checks, so it stays out of
    skipped_names, which check_skip_command would otherwise fill in the
    middle of a run.
    """
    if len(argv) != 4 or argv[1] != '--skip':
        print("usage: validate-logic.py [--skip NAME MESSAGE]", file=sys.stderr)
        return 2
    found = []
    skip(argv[2], argv[3], found, set())
    for line in found:
        print(line)
    return 1 if found else 0


def stale_expected_skips(skipped):
    """The names in DITANA_EXPECTED_SKIPS that are neither in SKIPPED nor decided elsewhere, in CI; outside CI none.

    An entry whose check no longer skips, say because the container has
    gained a German locale, would otherwise stay in the list, and should the
    check skip again one day, CI would let it pass without anybody noticing.
    kdlfmt skips in a hook of its own, so a run of the checks cannot tell
    whether it did.
    """
    if not in_ci():
        return []
    return [name for name in os.environ.get(EXPECTED_SKIPS, '').split()
            if name not in skipped and name not in SKIPS_DECIDED_ELSEWHERE]


@contextlib.contextmanager
def environment(values):
    """Sets the variables in VALUES, unsetting one whose value is None, and restores them all afterwards."""
    saved = {name: os.environ.get(name) for name in values}

    def put(assignments):
        for name, value in assignments.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    put(values)
    try:
        yield
    finally:
        put(saved)


SKIP_PROBE = "No probe here: skipping the probe."


def check_skip(out_errors):
    """A skip is an ℹ️ line outside CI, in CI an error unless DITANA_EXPECTED_SKIPS names it, and recorded either way.

    CI counts as set where the variable is set, as GitHub Actions sets it to
    true, but not where it is empty, false or 0, whatever the case of the
    letters and with blanks around it: FALSE and " false " are no CI either.
    DITANA_EXPECTED_SKIPS separates the names by blanks, and only a whole
    name counts: neither user nor systemd-user-manager covers user-manager.
    In every case the name goes into the record that stale_expected_skips()
    reads. Each case gives CI and DITANA_EXPECTED_SKIPS, None where the
    variable is unset, and whether the skip is an error.
    """
    name = "user-manager"
    cases = [
        (None, None, False), ("", None, False), ("false", None, False), ("FALSE", None, False),
        (" false ", None, False), ("0", None, False), (None, name, False),
        ("true", None, True), ("1", None, True), ("true", "", True), ("true", "user", True),
        ("true", f"systemd-{name}", True), ("true", f"german-locale {name}", False), ("TRUE", f"\t{name}\n", False),
    ]
    for ci, expected, error in cases:
        found, recorded, stdout = [], set(), io.StringIO()
        with environment({"CI": ci, EXPECTED_SKIPS: expected}), contextlib.redirect_stdout(stdout):
            skip(name, SKIP_PROBE, found, recorded)
        printed = stdout.getvalue()
        if error:
            ok = not printed and len(found) == 1 and found[0].startswith(f"❌ {SKIP_PROBE}") and name in found[0]
        else:
            ok = not found and printed.startswith(f"ℹ️  {SKIP_PROBE}") and name in printed
        if not ok or recorded != {name}:
            out_errors.append(f"❌ skip() with CI={ci!r} and {EXPECTED_SKIPS}={expected!r} printed {printed!r}, "
                              f"reported {found!r} and recorded {sorted(recorded)!r}; expected "
                              f"{'an error' if error else 'an ℹ️ line'} naming {name}, and {name} recorded.")


def check_skip_command(out_errors):
    """validate-logic.py --skip NAME MESSAGE exits with 1 where skip() makes the skip an error, and with 0 otherwise.

    The KDL syntax validation is a hook of its own in .pre-commit-config.yaml
    that runs before this script. Where kdlfmt is missing it skips through
    this command, so that the rule of skip() holds for it as well. The
    command takes exactly this form: an argument too few or too many, or a
    mistyped switch, is a usage error with exit status 2, so that a hook
    that gets the call wrong fails instead of passing as a skip. This check
    calls skip_command() in this process, case by case; whether the script
    itself ends there is the business of check_skip_command_runs_no_check.
    """
    cases = [
        (None, None, ["--skip", "kdlfmt", SKIP_PROBE], 0, f"ℹ️  {SKIP_PROBE}"),
        ("true", None, ["--skip", "kdlfmt", SKIP_PROBE], 1, f"❌ {SKIP_PROBE}"),
        ("true", "kdlfmt", ["--skip", "kdlfmt", SKIP_PROBE], 0, f"ℹ️  {SKIP_PROBE}"),
        (None, None, ["--skip", "kdlfmt"], 2, None),
        (None, None, ["--skip", "kdlfmt", SKIP_PROBE, SKIP_PROBE], 2, None),
        (None, None, ["--skp", "kdlfmt", SKIP_PROBE], 2, None),
    ]
    for ci, expected, args, status, start in cases:
        stdout, stderr = io.StringIO(), io.StringIO()
        with (environment({"CI": ci, EXPECTED_SKIPS: expected}), contextlib.redirect_stdout(stdout),
              contextlib.redirect_stderr(stderr)):
            got = skip_command(["validate-logic.py"] + args)
        if start is None:
            ok = got == status and not stdout.getvalue() and "usage:" in stderr.getvalue()
        else:
            ok = got == status and stdout.getvalue().startswith(start) and not stderr.getvalue()
        if not ok:
            out_errors.append(f"❌ validate-logic.py {shlex.join(args)} with CI={ci!r} and {EXPECTED_SKIPS}="
                              f"{expected!r}: exit status {got}, printed {stdout.getvalue()!r} and "
                              f"{stderr.getvalue()!r}; expected {status}.")


SKIP_COPY = 'DITANA_VALIDATE_SKIP_COPY'


def check_skip_command_runs_no_check(out_errors):
    """validate-logic.py --skip NAME MESSAGE ends with skip_command(), before the first check.

    check_skip_command calls skip_command() in this process, so it cannot
    see whether the script gets there. Should the branch at the top of the
    checks break, --skip would run all of them and end with 0 where they
    pass, and the KDL syntax validation would pass in CI where kdlfmt is
    missing. So this check runs the script itself, in CI with no skip
    expected, and wants the one error line of skip_command() and exit status
    1. A copy that got past the branch would come to this check as well, and
    DITANA_VALIDATE_SKIP_COPY in its environment keeps it from starting a
    copy of its own, and that one another, without end.
    """
    if os.environ.get(SKIP_COPY) is not None:
        return
    args = ["--skip", "kdlfmt", SKIP_PROBE]
    env = {name: value for name, value in os.environ.items() if name != EXPECTED_SKIPS}
    env.update({"CI": "true", SKIP_COPY: "1"})
    run = subprocess.run([sys.executable, os.path.abspath(__file__)] + args, env=env, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True)
    lines = run.stdout.splitlines()
    if (run.returncode != 1 or len(lines) != 1 or not lines[0].startswith(f"❌ {SKIP_PROBE}")
            or "kdlfmt" not in lines[0]):
        out_errors.append(f"❌ validate-logic.py {shlex.join(args)} in CI with no skip expected: exit status "
                          f"{run.returncode}, printed {lines[:3]!r} and {run.stderr.splitlines()[:3]!r}; expected "
                          f"exit status 1 and only the error line of the skip.")


def check_stale_expected_skips(out_errors):
    """In CI, a name in DITANA_EXPECTED_SKIPS whose check did not skip is stale, unless another hook decides it.

    A stale entry would let its skip pass in CI without notice once the
    check skips again. kdlfmt skips in the KDL syntax validation, a hook of
    its own, so this run cannot tell whether it did. Outside CI the list
    means nothing, and only a whole name counts. Each case gives CI and
    DITANA_EXPECTED_SKIPS, None where the variable is unset, the names that
    skipped and the stale ones.
    """
    cases = [
        (None, "user-manager", set(), []),
        ("false", "user-manager", set(), []),
        ("true", None, {"user-manager"}, []),
        ("true", "user-manager german-locale", {"user-manager", "german-locale"}, []),
        ("true", "user-manager german-locale", {"user-manager"}, ["german-locale"]),
        ("true", "german-locale user-manager", set(), ["german-locale", "user-manager"]),
        ("true", "kdlfmt user-manager", {"user-manager"}, []),
        ("true", "user", {"user-manager"}, ["user"]),
    ]
    for ci, expected, skipped, stale in cases:
        with environment({"CI": ci, EXPECTED_SKIPS: expected}):
            got = stale_expected_skips(skipped)
        if got != stale:
            out_errors.append(f"❌ stale_expected_skips() with CI={ci!r}, {EXPECTED_SKIPS}={expected!r} and the "
                              f"skips {sorted(skipped)!r} returned {got!r}; expected {stale!r}.")


def check_skips_go_through_skip(out_errors):
    """No code in this script but skip() prints ℹ️, the mark of a skip.

    A check that printed its own skip line would go past the rule of skip():
    in CI it would pass where DITANA_EXPECTED_SKIPS does not name it, the
    way the checks against the repositories went missing in CI before, and
    stale_expected_skips() would never hear of it. So the source of this
    script is parsed, and every call of print outside skip() whose
    arguments hold a string with ℹ️ in it is reported with its line.
    """
    with open(__file__, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    inside = {id(node) for definition in ast.walk(tree)
              if isinstance(definition, ast.FunctionDef) and definition.name == "skip"
              for node in ast.walk(definition)}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"
                and id(node) not in inside
                and any(isinstance(part, ast.Constant) and isinstance(part.value, str) and "ℹ" in part.value
                        for part in ast.walk(node))):
            out_errors.append(f"❌ validate-logic.py, line {node.lineno}: a check prints ℹ️ itself instead of "
                              f"skipping through skip().")


if len(sys.argv) > 1:
    sys.exit(skip_command(sys.argv))

config_path = '/tmp/ditana-config.json'
try:
    with open(config_path) as f:
        config = json.load(f)
except FileNotFoundError:
    print(f"❌ Could not find {config_path}. Ensure 'validate-kdl-via-json' runs first.")
    sys.exit(1)

settings = config.get('settings',[])
errors = False

print("🔍 Checking how a check skips where something is missing...")
skip_errors = []
check_skip(skip_errors)
check_skip_command(skip_errors)
check_skip_command_runs_no_check(skip_errors)
check_stale_expected_skips(skip_errors)
check_skips_go_through_skip(skip_errors)
for line in skip_errors:
    print(line)
if skip_errors:
    errors = True

# ---------------------------------------------------------------------------
# The GitHub workflows responsible for executing these checks.
# ---------------------------------------------------------------------------

WORKFLOWS = ('.github/workflows/release.yml', '.github/workflows/release-develop.yml',
             '.github/workflows/daily-check.yml')
DAILY_WORKFLOW = '.github/workflows/daily-check.yml'


def check_workflows_verbose(out_errors):
    """Every workflow runs pre-commit with --verbose, so that its log shows the skips of a run that passes.

    pre-commit shows the output of a hook that passes only with --verbose.
    Without it, nothing in the log of a passing run would show which checks
    skipped, nor that DITANA_EXPECTED_SKIPS expects them, and so nothing
    would show that the rule of skip() is in force at all.
    """
    for path in WORKFLOWS:
        with open(path) as f:
            calls = [line.split() for line in f if "pre-commit run" in line and not line.lstrip().startswith("#")]
        if not calls or any(not {"--verbose", "-v"} & set(call) for call in calls):
            out_errors.append(f"❌ {path} does not run pre-commit with --verbose, so a log of it that passes "
                              f"would not show the skips.")


def check_daily_workflow_by_hand(out_errors):
    """The daily workflow can be started by hand: workflow_dispatch is one of the events under its on:.

    Otherwise a change to the workflow, or a fix for what it found in the
    repositories, could only be tried out by waiting for its next scheduled
    run.
    """
    with open(DAILY_WORKFLOW) as f:
        text = f.read()
    if not re.search(r'^on:[ \t]*\n(?:(?:[ \t]+.*|[ \t]*)\n)*?[ \t]+workflow_dispatch:', text, re.M):
        out_errors.append(f"❌ {DAILY_WORKFLOW} cannot be started by hand: workflow_dispatch is missing under its on:.")


print("🔍 Checking the GitHub workflows...")
workflow_errors = []
check_workflows_verbose(workflow_errors)
check_daily_workflow_by_hand(workflow_errors)
for line in workflow_errors:
    print(line)
if workflow_errors:
    errors = True

def run_check(cmd, stdin_str=""):
    try:
        res = subprocess.run(cmd, input=stdin_str, text=True, capture_output=True)
        if res.returncode != 0:
            return False, res.stderr if res.stderr else res.stdout
        return True, ""
    except FileNotFoundError:
        return False, f"Command not found: {cmd[0]}"

if not shutil.which("shellcheck"):
    print("❌ shellcheck is not installed or not found in PATH.")
    sys.exit(1)

referenced_files = set()

print("🔍 Checking referenced files...")
for s in settings:
    name = s.get('name', 'unknown')
    for f in s.get('files',[]):
        path = os.path.join("folders", f.lstrip("/"))
        if not os.path.exists(path):
            print(f"❌ Setting '{name}' references missing file: {path}")
            errors = True
        elif os.path.isdir(path):
            print(f"❌ Setting '{name}' references a directory: {path}. The installer uses 'cp' without '-R', so 'files' must only contain paths to individual files.")
            errors = True
        else:
            referenced_files.add(path)

print("🔍 Checking uniqueness of settings...")
all_names = [s['name'] for s in settings if 'name' in s]
duplicates = {n for n in all_names if all_names.count(n) > 1}
if duplicates:
    print(f"❌ Duplicate setting names: {sorted(duplicates)}")
    errors = True

USERNS_BWRAP = '/usr/bin/bwrap'
USERNS_EXECUTOR = '/usr/lib/systemd/systemd-executor'


def check_userns_executor_with_bwrap(all_settings, out_errors):
    """Every setting that allows systemd-executor a user namespace allows bwrap one too, and the other way round.

    Through the executor any program can run in a user namespace, and code
    loaded into it with LD_PRELOAD can create one holding every capability.
    Wherever bwrap is allowed, both are open already, so the executor is
    allowed by the settings that allow bwrap, and not beside "base", as the
    comment at flatpak in base-packages.kdl explains. Allowed by a setting
    that does not allow bwrap, it would open user namespaces on a system
    where that setting is selected and none that allows bwrap is. Left out
    of a new setting that allows bwrap, it would be missing wherever that
    setting is the only one selected that allows bwrap, and the services of
    the user manager would lose the parts of their sandbox that need a user
    namespace.
    """
    for s in all_settings:
        name = s.get('name', 'unknown')
        allowed = s.get('userns-allow', [])
        if USERNS_EXECUTOR in allowed and USERNS_BWRAP not in allowed:
            out_errors.append(f"❌ Setting '{name}' allows {USERNS_EXECUTOR} a user namespace but not "
                              f"{USERNS_BWRAP}: through the executor any program can run in a user namespace, "
                              f"which is open already only where bwrap is allowed.")
        elif USERNS_BWRAP in allowed and USERNS_EXECUTOR not in allowed:
            out_errors.append(f"❌ Setting '{name}' allows {USERNS_BWRAP} a user namespace but not "
                              f"{USERNS_EXECUTOR}: wherever no other selected setting allows the executor, the "
                              f"services of the user manager lose the parts of their sandbox that need a user "
                              f"namespace.")


print("🔍 Checking that bwrap and systemd-executor are allowed a user namespace by the same settings...")
userns_pair_errors = []
check_userns_executor_with_bwrap(settings, userns_pair_errors)
for line in userns_pair_errors:
    print(line)
if userns_pair_errors:
    errors = True

SYSCTL_KEY_RE = re.compile(r'[a-z][a-z0-9_]*(\.[a-z0-9_*-]+)+')

scripts_to_check =[]

print("🔍 Validating chroot scripts and shell code...")
for s in settings:
    name = s.get('name', 'unknown')

    for line in s.get('chroot-script',[]):
        if '/etc/skel/' in line:
            print(f"❌ Setting '{name}' uses '/etc/skel/' in 'chroot-script'. Use 'early-chroot-script' instead. Line: {line}")
            errors = True

    # The guard matches an executable by the file it finds at this path, so a
    # relative path would be resolved against whatever directory the loader
    # happens to run in. There is no sensible reading of one here.
    for path in s.get('userns-allow',[]):
        if not path.startswith('/'):
            print(f"❌ Setting '{name}' declares 'userns-allow' with a relative path: {path}")
            errors = True

    for entry in s.get('sysctl',[]):
        key, value = entry[0], entry[1]
        if not SYSCTL_KEY_RE.fullmatch(key):
            print(f"❌ Setting '{name}' declares a sysctl key that is not one: {key}")
            errors = True
        # The value ends up to the right of '=' on a line of its own, so a value
        # carrying a newline or a '#' would silently write something else.
        if value == '' or any(c in value for c in '#\n\r'):
            print(f"❌ Setting '{name}' declares an unusable sysctl value for '{key}': {value!r}")
            errors = True

    for key in['first-login-commands', 'login-commands', 'chroot-script', 'early-chroot-script', 'root-script']:
        lines = s.get(key, [])
        if lines:
            filtered_lines =[]
            for line in lines:
                if line.strip().startswith('`') and line.strip().endswith('`'):
                    continue
                filtered_lines.append(line)

            if not filtered_lines:
                continue

            script_content = "#!/bin/bash\n" + "\n".join(filtered_lines) + "\n"

            ok, msg = run_check(["bash", "-n"], script_content)
            if not ok:
                print(f"❌ Syntax error in '{name}' -> {key}:\n{msg.strip()}")
                errors = True

            shellcheck_cmd =[
                "shellcheck",
                "--norc",
                "-s", "bash",
                "--enable=require-double-brackets",
                "-e", "SC2129,SC1091,SC2219,SC2207,SC2145",
                "-"
            ]

            ok, msg = run_check(shellcheck_cmd, script_content)
            if not ok:
                print(f"❌ Shellcheck failed in '{name}' -> {key}:\n{msg.strip()}")
                errors = True

    for key in['first-login-scripts', 'login-scripts']:
        for p in s.get(key,[]):
            full_path = os.path.join("folders", p.lstrip("/"))
            if os.path.isfile(full_path):
                scripts_to_check.append((name, key, full_path))

for name, key, path in scripts_to_check:
    ok, msg = run_check(["bash", "-n", path])
    if not ok:
        print(f"❌ Syntax error in '{name}' -> {key} file '{path}':\n{msg.strip()}")
        errors = True

    shellcheck_cmd_file =[
        "shellcheck",
        "--norc",
        "-s", "bash",
        "--enable=require-double-brackets",
        "-e", "SC2129,SC1091,SC2219,SC2207,SC2145",
        path
    ]
    ok, msg = run_check(shellcheck_cmd_file)
    if not ok:
        print(f"❌ Shellcheck failed in '{name}' -> {key} file '{path}':\n{msg.strip()}")
        errors = True

# ---------------------------------------------------------------------------
# Backtick balance + setting-existence validation
#
# Mirrors the tokenizer in Settings.rakumod (!evaluate-logical-dependency-internal):
#   - Variable identifiers match  [a-zA-Z_][a-zA-Z0-9_-]*
#   - Reserved words OR / AND / NOT / True / False are not variables
# Numeric literals like "24" do not match because the regex requires the
# first character to be alphabetic or underscore.
# ---------------------------------------------------------------------------

VALID_KEYWORDS = {'AND', 'OR', 'NOT', 'True', 'False'}
SETTING_NAME_RE = re.compile(r'[a-zA-Z_][a-zA-Z0-9_-]*')

# Logical-expression fields: backtick-wrapped string is a tristate boolean
# expression over other settings.
LOGIC_FIELDS = ('default-value', 'available')

# Script-list fields: a fully-backtick-wrapped line is Raku-interpolated at
# script generation time; otherwise the line is passed verbatim to bash.
INTERP_LIST_FIELDS = (
    'chroot-script',
    'early-chroot-script',
    'root-script',
    'first-login-commands',
    'login-commands',
)

def collect_setting_names(cfg):
    return {s['name'] for s in cfg.get('settings', []) if 'name' in s}

def is_backtick_code(value):
    return isinstance(value, str) and len(value) >= 2 and value[0] == '`' and value[-1] == '`'

def has_unbalanced_backticks(value):
    if not isinstance(value, str) or not value:
        return False
    if len(value) == 1:
        return value == '`'
    return value.startswith('`') != value.endswith('`')

def referenced_names(expr):
    """Identifiers in a logical expression, minus reserved words."""
    return {m.group(0) for m in SETTING_NAME_RE.finditer(expr) if m.group(0) not in VALID_KEYWORDS}

def check_logic_value(value, owner_label, field, valid_names, out_errors):
    if not isinstance(value, str):
        return  # plain booleans / integers are fine
    if has_unbalanced_backticks(value):
        which = "missing closing" if value.startswith('`') else "missing opening"
        out_errors.append(
            f"❌ {owner_label} field '{field}' has unbalanced backticks "
            f"({which}): {value!r}"
        )
        return  # don't try to parse a malformed expression
    if is_backtick_code(value):
        for ref in referenced_names(value[1:-1]):
            if ref not in valid_names:
                out_errors.append(
                    f"❌ {owner_label} field '{field}' references unknown setting "
                    f"'{ref}': {value!r}"
                )

def check_script_lines(setting, owner_label, out_errors):
    for field in INTERP_LIST_FIELDS:
        for line in setting.get(field, []):
            if has_unbalanced_backticks(line):
                which = "missing closing" if line.startswith('`') else "missing opening"
                out_errors.append(
                    f"❌ {owner_label} field '{field}' has line with unbalanced backticks "
                    f"({which}): {line!r}"
                )

def walk_installation_step(step, valid_names, out_errors, path=""):
    name = step.get('name', '<unnamed>')
    full_path = f"{path}{name}"
    label = f"Step '{full_path}'"
    for field in LOGIC_FIELDS:
        if field in step:
            check_logic_value(step[field], label, field, valid_names, out_errors)
    for child in step.get('categories', []):
        walk_installation_step(child, valid_names, out_errors, path=f"{full_path} → ")

print("🔍 Validating backtick balance and setting references...")

valid_setting_names = collect_setting_names(config)
logic_errors = []

for s in settings:
    label = f"Setting '{s.get('name', '<unnamed>')}'"
    for field in LOGIC_FIELDS:
        if field in s:
            check_logic_value(s[field], label, field, valid_setting_names, logic_errors)
    check_script_lines(s, label, logic_errors)

for step in config.get('installation-steps', []):
    walk_installation_step(step, valid_setting_names, logic_errors)

for line in logic_errors:
    print(line)
if logic_errors:
    errors = True

# ---------------------------------------------------------------------------
# The expressions of extra-validation.
#
# Where an input breaks the rule of a step, the installer shows the expression
# in a box, on the console of the live system.
# ---------------------------------------------------------------------------


def installation_steps(steps, path=""):
    """Each of STEPS, at any depth of their categories, as (path, step), the path written as walk_installation_step() writes it."""
    found = []
    for step in steps:
        full_path = f"{path}{step.get('name', '<unnamed>')}"
        found.append((full_path, step))
        found += installation_steps(step.get('categories', []), f"{full_path} → ")
    return found


def check_extra_validation_ascii(steps, out_errors):
    """No extra-validation holds a character outside ASCII.

    Where an input breaks the rule, the box shows the expression on the
    console, and the Terminus fonts of the console, ter-112n to ter-132b,
    lack ∈ and ∉: of "$_ ∈ 50..2000", the box shows <Keyboard Delay> and
    50..2000 with a replacement character between them. Each of these fonts
    holds every printable character of ASCII, and Raku writes its operators
    in ASCII as well, ∈ as (elem) and ∉ as !(elem), and a range check reads
    50 <= $_ <= 2000.
    """
    for path, step in installation_steps(steps):
        outside = sorted({char for char in step.get('extra-validation', '') if not char.isascii()})
        if outside:
            listed = ", ".join(f"{char} (U+{ord(char):04X})" for char in outside)
            out_errors.append(f"❌ Step '{path}' has an extra-validation with {listed}, outside ASCII: the box that "
                              f"shows the expression where an input breaks it would show a replacement character "
                              f"on the console in its place.")


print("🔍 Checking that every extra-validation is written in ASCII...")
extra_validation_errors = []
check_extra_validation_ascii(config.get('installation-steps', []), extra_validation_errors)
for line in extra_validation_errors:
    print(line)
if extra_validation_errors:
    errors = True

# The box in which ask-for-setting, in AskForSetting.rakumod of the installer,
# shows the expression of an extra-validation that an input breaks: its title,
# its height and width in characters, and the line above the expression.
BOX_TITLE = "Invalid Input"
BOX_HEIGHT = 11
BOX_WIDTH = 70
BOX_HEADER = "Your input does not pass the validation:"

# The columns and rows of the tmux pane in which dialog draws the box.
BOX_SCREEN = (80, 24)

# How long dialog and tmux may take, in seconds, how long draw_box waits
# between two readings of the pane, and how many readings in a row have to
# agree before the screen counts as drawn.
BOX_TIMEOUT = 10
BOX_POLL = 0.05
BOX_STEADY = 3


def validation_box_text(name, rule):
    """The text of the box that the step NAME shows where an input breaks its extra-validation RULE, as ask-for-setting builds it.

    In place of $_ stands the name of the step in angle brackets, which
    kebab-to-title of the installer turns into a title, such as <Host Name>
    for host-name. Here the hyphens become blanks and the letters keep their
    case, since dialog breaks a line at the same places whatever the case
    of its letters.
    """
    return f"\n{BOX_HEADER}\n\n" + rule.replace("$_", f"<{name.replace('-', ' ')}>")


def draw_box(dialog, tmux, text):
    """The rows of the screen on which DIALOG shows TEXT in the box of ask-for-setting, in a pane of TMUX, as (rows, None), or (None, why) where the screen does not settle.

    The installer runs dialog in a tmux session, and so does this function:
    with the title and the size that ask-for-setting gives the box, in
    C.UTF-8, the locale of the live system, and with an empty dialogrc, so
    that no dialogrc of this machine applies. That of the installer sets
    the colours and turns the shadow off, which moves the box by a column
    and changes nothing within it. The box keeps its size on any screen
    that holds it, such as the pane of BOX_SCREEN. The screen counts as
    drawn once it shows anything and BOX_STEADY readings in a row agree.
    The box waits for a key, so a dialog that has ended by then has shown
    no box, and the pane outlives it, so that WHY shows what it said. tmux
    runs a server of its own, whose socket lies in a directory that goes
    with it.
    """
    with tempfile.TemporaryDirectory() as workdir:
        conf = os.path.join(workdir, "tmux.conf")
        with open(conf, "w") as f:
            f.write("set -g remain-on-exit on\nset -g status off\n")
        server = [tmux, "-S", os.path.join(workdir, "socket"), "-f", conf]
        env = {name: value for name, value in os.environ.items() if name not in ("TMUX", "TMUX_PANE")}
        env.update(DIALOGRC=os.devnull, LC_ALL="C.UTF-8")

        def tmux_run(*args):
            return subprocess.run(server + list(args), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  encoding="utf-8", errors="replace", timeout=BOX_TIMEOUT)

        try:
            start = tmux_run("new-session", "-d", "-x", str(BOX_SCREEN[0]), "-y", str(BOX_SCREEN[1]), dialog,
                             "--title", BOX_TITLE, "--msgbox", text, str(BOX_HEIGHT), str(BOX_WIDTH))
            if start.returncode != 0:
                return None, f"tmux exits with {start.returncode}: {start.stderr.strip()!r}"
            readings = []
            deadline = time.monotonic() + BOX_TIMEOUT
            while time.monotonic() < deadline:
                reading = tmux_run("capture-pane", "-p")
                if reading.returncode != 0:
                    return None, f"tmux capture-pane exits with {reading.returncode}: {reading.stderr.strip()!r}"
                readings = (readings + [reading.stdout.splitlines()])[-BOX_STEADY:]
                if (len(readings) == BOX_STEADY and any(row.strip() for row in readings[-1])
                        and all(rows == readings[-1] for rows in readings)):
                    if tmux_run("display-message", "-p", "#{pane_dead}").stdout.strip() == "1":
                        return None, f"dialog ends instead of waiting for a key:\n{screen_box(readings[-1])}"
                    return readings[-1], None
                time.sleep(BOX_POLL)
            return None, f"the screen did not settle within {BOX_TIMEOUT} s: {readings[-1:]!r}"
        except subprocess.TimeoutExpired:
            return None, f"tmux did not answer within {BOX_TIMEOUT} s"
        finally:
            with contextlib.suppress(subprocess.TimeoutExpired):
                tmux_run("kill-server")


def box_shows_whole(rows, text):
    """Whether the box on the screen ROWS shows TEXT whole: each of its characters but the blanks and line breaks, in order.

    dialog breaks the lines at blanks of its own choosing and leaves out
    what does not fit below the last row of the box, so only the characters
    between the blanks are compared. Each row of the box lies between two
    characters of the frame, which it loses before the rows are read one
    after the other. The frame is drawn with lines from Unicode or, without
    a UTF-8 locale, with the letters that stand for them, and either way it
    takes one character at each end of a row.
    """
    shown = "".join("".join(row.strip()[1:-1].split()) for row in rows)
    return "".join(text.split()) in shown


def screen_box(rows):
    """The rows of ROWS that hold anything, less the blanks in front of them all, to show the box in a message."""
    filled = [row.rstrip() for row in rows if row.strip()]
    indent = min((len(row) - len(row.lstrip()) for row in filled), default=0)
    return "\n".join(row[indent:] for row in filled)


def check_validation_box_text(out_errors):
    """validation_box_text() builds the text as ask-for-setting does: a line break, the line above the expression, a blank line, and the expression with the name of the step in angle brackets in place of each $_.

    The text decides where dialog breaks the lines, and a text shorter than
    the installer's would let an expression pass that the box hides. The
    blanks in place of the hyphens matter as well: dialog breaks a line at
    a blank, as between <Host and Name>, but not after a hyphen.
    """
    got = validation_box_text("host-name", "$_.chars <= 63 and not $_.ends-with('-')")
    expected = f"\n{BOX_HEADER}\n\n<host name>.chars <= 63 and not <host name>.ends-with('-')"
    if got != expected:
        out_errors.append(f"❌ validation_box_text() builds {got!r}; expected {expected!r}, the text that "
                          f"ask-for-setting shows.")


def box_faults(dialog, tmux, steps, out_errors):
    """Reports each of STEPS, at any depth of their categories, whose box does not show the whole expression of its extra-validation, or for which DIALOG draws no box in a pane of TMUX.

    Steps whose boxes come out alike, such as the two that ask for
    host-name, share one drawing.
    """
    drawn = {}
    for path, step in installation_steps(steps):
        if not step.get('extra-validation'):
            continue
        text = validation_box_text(step.get('name', ''), step['extra-validation'])
        if text not in drawn:
            drawn[text] = draw_box(dialog, tmux, text)
        rows, problem = drawn[text]
        if problem:
            out_errors.append(f"❌ dialog draws no box for the extra-validation of step '{path}': {problem}")
        elif not box_shows_whole(rows, text):
            out_errors.append(f"❌ The box that step '{path}' shows where an input breaks its extra-validation, "
                              f"{BOX_WIDTH} by {BOX_HEIGHT} characters, does not show the whole expression:\n"
                              f"{screen_box(rows)}")


def check_box_faults(dialog, tmux, out_errors):
    """box_faults() reports a step whose box hides the end of its expression, among the categories of another step, and passes a step whose expression the box shows whole.

    check_extra_validation_box rests on it, and on the expressions of the
    configuration alone it would also pass if box_faults() found every
    expression whole, or never looked into the categories. The long
    expression, probe-1 and probe-2 and so on up to probe-40, takes twice
    as many rows as the box has for it, so that where the box cuts it off
    does not depend on where dialog breaks the lines.
    """
    long_rule = " and ".join(f"probe-{number}" for number in range(1, 41))
    steps = [{'name': 'probe-short', 'type': 'ask-for-setting', 'extra-validation': '50 <= $_ <= 2000'},
             {'name': 'probe-categories', 'type': 'categories', 'categories': [
                 {'name': 'probe-long', 'type': 'ask-for-setting', 'extra-validation': long_rule}]}]
    found = []
    box_faults(dialog, tmux, steps, found)
    if len(found) != 1 or "'probe-categories → probe-long'" not in found[0]:
        out_errors.append(f"❌ box_faults() reports {found!r} of a step whose expression the box holds and of one "
                          f"among the categories of another whose expression is twice too long for it; expected "
                          f"one error, for 'probe-categories → probe-long'.")


def check_extra_validation_box(steps, out_errors):
    """The box that a step shows where an input breaks its extra-validation shows the whole expression, drawn by the real dialog in tmux as the installer draws it, and the check skips where dialog or tmux is missing.

    The box keeps its size, 70 by 11 characters, however long the
    expression. dialog leaves out the rows that do not fit and shows no
    more of them than a percentage in the frame, so the user would read a
    rule that breaks off in the middle. When this check came about, the
    expressions of host-name and user-name filled the box to its last row.
    dialog also reads a backslash followed by n as a line break, and the
    line breaks of a text that holds such a pair as blanks, so the box
    would not show the pair in an expression either. Only dialog can tell
    where it breaks the lines: a model of it in Python would be a second
    dialog, wrong exactly where it differs from the first. The workflows
    install dialog and tmux, so the check runs in the CI, and its skip
    would be an error there.
    """
    dialog, tmux = shutil.which("dialog"), shutil.which("tmux")
    if dialog is None or tmux is None:
        missing = " and no ".join(name for name, found in (("dialog", dialog), ("tmux", tmux)) if found is None)
        skip("dialog-tmux", f"No {missing} here: skipping the check that the box of each extra-validation shows the "
             f"whole expression.", out_errors)
        return
    check_box_faults(dialog, tmux, out_errors)
    box_faults(dialog, tmux, steps, out_errors)


print("🔍 Checking that the box of every extra-validation shows the whole expression...")
extra_validation_box_errors = []
check_validation_box_text(extra_validation_box_errors)
check_extra_validation_box(config.get('installation-steps', []), extra_validation_box_errors)
for line in extra_validation_box_errors:
    print(line)
if extra_validation_box_errors:
    errors = True

# ---------------------------------------------------------------------------
# The rule for the name of the computer.
#
# Two steps ask for host-name, at the top for profile-developer and under
# Advanced Settings, and the installer writes the answer to /etc/hostname on
# every machine. Both used to check it with validation="name", the rule for
# user names, which let an underscore through and refused a leading digit and
# a name of more than 32 characters.
# ---------------------------------------------------------------------------

HOST_NAME = 'host-name'

# Each name the rule is tried on, whether the rule accepts it, and what makes
# it a case of its own. A computer name is one label of DNS, as RFC 1123 and
# hostname(5) describe it: 1 to 63 characters, each a lowercase letter from a
# to z, a digit or a hyphen, the first and the last no hyphen. It consists
# neither of digits only nor of 0x followed by hexadecimal digits, since
# getaddrinfo, and with it ping, ssh and every other program, reads such a
# name as an IPv4 address. 0x, 0xford and a0x1 hold 0x and are names all the
# same: getaddrinfo gives none of them an address. Without them, a rule that
# refused every name beginning with 0x, as /^ 0x / does, or one that lost the
# ^ or the $ around 0x and the hexadecimal digits, would pass, since 0xcafe is
# the only name it has to refuse for its 0x.
HOST_NAME_CASES = (
    ("ditana-ohgai", True, "has the shape of the names that generate-host-name makes up and the box offers"),
    ("web-01", True, "holds lowercase letters, a hyphen and digits"),
    ("1st-floor", True, "begins with a digit, as RFC 1123 allows"),
    ("a", True, "has a single character"),
    ("24-7", True, "holds digits and a hyphen and so is a name to getaddrinfo"),
    ("0x", True, "is 0x with no hexadecimal digit after it and so is a name to getaddrinfo"),
    ("0xford", True, "goes on past the hexadecimal digits after its 0x and so is a name to getaddrinfo"),
    ("a0x1", True, "holds 0x and a hexadecimal digit, but not at its beginning, and so is a name to getaddrinfo"),
    ("a--b", True, "holds two hyphens in a row, as RFC 1123 allows"),
    ("x" * 63, True, "has 63 characters, as many as a label of DNS may have"),
    ("", False, "is empty"),
    ("1234", False, "consists of digits only and so is the address 0.0.4.210 to ping"),
    ("0xcafe", False, "is 0x followed by hexadecimal digits and so is the address 0.0.202.254 to ping"),
    ("x" * 64, False, "has 64 characters, one more than a label of DNS may have"),
    ("web_01", False, "holds an underscore, as the rule for user names allows"),
    ("Web-01", False, "holds an uppercase letter"),
    ("-web", False, "begins with a hyphen"),
    ("web-", False, "ends with a hyphen"),
    ("web.example", False, "holds a dot and so is two labels"),
    ("web 01", False, "holds a blank"),
    ("café", False, "holds a letter outside ASCII"),
    ("web\u0663", False, "holds a digit outside ASCII, the Arabic-Indic three"),
)

# Evaluates the rule, its first argument, on each name after it, the way
# ask-for-setting in AskForSetting.rakumod of the installer evaluates an
# extra-validation: in a given block that makes the name $_. Prints a line for
# each name, True or False, or "died:" and the first line of what the rule
# died of.
RULE_PROBE = r'''use v6.d;
use MONKEY-SEE-NO-EVAL;
my ($rule, @names) = @*ARGS;
for @names -> $name {
    my $passes = try { given $name { so EVAL $rule } };
    put $! ?? "died: {$!.message.lines.head}" !! $passes;
}
'''

# The time raku may take for all names of HOST_NAME_CASES. It takes about a
# second.
RULE_PROBE_TIMEOUT = 60

# The variable that rule_verdicts sets to 1 for raku. It keeps the specializer
# of MoarVM off, which from about the 150th name of a run on makes $_ inside
# the EVAL Any (see check_rule_probe_specializer_off).
RULE_PROBE_SWITCH = 'MVM_SPESH_DISABLE'

# The values of validation that the installer knows. It passes over any other
# without a word.
KNOWN_VALIDATIONS = ('name', 'integer', 'number')

# What check_host_name_steps says of a validation beside the rule, for one of
# KNOWN_VALIDATIONS and for any other value.
ADDS_A_RULE = "adds a rule of its own to the extra-validation"
PASSED_OVER = "which the installer passes over without a word"


def host_name_steps(steps):
    """Each of STEPS that asks for host-name, at any depth of their categories, as (path, step), the path written as walk_installation_step() writes it."""
    return [(path, step) for path, step in installation_steps(steps)
            if step.get('type') == 'ask-for-setting' and step.get('name') == HOST_NAME]


def last_paragraph(text):
    """The last of the paragraphs of TEXT, which blank lines separate, or the empty string where TEXT has none."""
    paragraphs = [part.strip() for part in re.split(r'\n[ \t]*\n', text) if part.strip()]
    return paragraphs[-1] if paragraphs else ""


def check_host_name_steps(steps, out_errors):
    """Both steps that ask for host-name check it with the same extra-validation and no validation, and end their text with the same paragraph.

    The two steps set the one setting, so a rule that differed between them
    would let a name through the one box that the other refuses. The
    installer knows three values of validation, name, integer and number,
    and passes over any other without a word, the ISOs already published
    included, whereas every installer evaluates extra-validation. So the
    rule for computer names is an extra-validation, and a validation beside
    it would either add a rule of its own or read as a rule that nothing
    applies: name, the rule for user names, would refuse a leading digit
    again, and integer and number turn the answer into a number. Where a
    name breaks the rule, the box shows the line "Your input does not pass
    the validation:" and the expression, with <Host Name> in place of $_,
    and nothing else, so the last paragraph of each text states the rule in
    words, the same in both. Fewer than two such steps leave nothing to
    compare, and the check would pass on any rule.
    """
    found = host_name_steps(steps)
    if len(found) < 2:
        out_errors.append(f"❌ {len(found)} step(s) ask for {HOST_NAME}, {[path for path, _ in found]!r}; expected "
                          f"two, at the top for profile-developer and under Advanced Settings, whose rules the "
                          f"check compares.")
    for path, step in found:
        if step.get('validation') in KNOWN_VALIDATIONS:
            out_errors.append(f"❌ Step '{path}' checks {HOST_NAME} with validation={step['validation']!r}, which "
                              f"{ADDS_A_RULE}: name is the rule for user names, and integer and number turn the "
                              f"answer into a number.")
        elif 'validation' in step:
            out_errors.append(f"❌ Step '{path}' has validation={step['validation']!r} beside the extra-validation of "
                              f"{HOST_NAME}, a value {PASSED_OVER}, as it does every value but name, integer and "
                              f"number, so it reads as a rule that nothing applies.")
        if not step.get('extra-validation'):
            out_errors.append(f"❌ Step '{path}' has no extra-validation, so its box lets any name for {HOST_NAME} "
                              f"through.")
    if len({step.get('extra-validation') for _, step in found}) > 1:
        listed = "; ".join(f"'{path}' has {step.get('extra-validation')!r}" for path, step in found)
        out_errors.append(f"❌ The steps that ask for {HOST_NAME} check it with different rules: {listed}.")
    if len({last_paragraph(step.get('instruction', '')) for _, step in found}) > 1:
        listed = "; ".join(f"'{path}' ends with {last_paragraph(step.get('instruction', ''))!r}"
                           for path, step in found)
        out_errors.append(f"❌ The steps that ask for {HOST_NAME} end their text with different paragraphs, where "
                          f"each states the rule in words: {listed}.")


def check_host_name_validation_reported(out_errors):
    """check_host_name_steps says what a validation beside the rule does: name, integer and number add a rule of their own, and the installer passes over any other value without a word.

    No step of the configuration has a validation for host-name, so the
    check runs on two steps made up for the purpose, alike but for the
    validation of the first. hostname stands for a value the installer does
    not know, one that reads like a rule for computer names. Said of such a
    value, "adds a rule of its own" would send whoever reads the message
    looking for a rule that no installer applies, the ISOs already published
    included.
    """
    step = {'name': HOST_NAME, 'type': 'ask-for-setting', 'extra-validation': 'True', 'instruction': 'The rule.'}
    cases = (('name', ADDS_A_RULE, PASSED_OVER), ('integer', ADDS_A_RULE, PASSED_OVER),
             ('number', ADDS_A_RULE, PASSED_OVER), ('hostname', PASSED_OVER, ADDS_A_RULE))
    for value, says, not_says in cases:
        found = []
        check_host_name_steps([dict(step, validation=value), step], found)
        if len(found) != 1 or f"validation={value!r}" not in found[0] or says not in found[0] or not_says in found[0]:
            out_errors.append(f"❌ check_host_name_steps reports {found!r} of a step with validation={value!r} beside "
                              f"the rule; expected one error saying of the value '{says}' and not '{not_says}'.")


def rule_verdicts(raku, rule, names):
    """What the extra-validation RULE makes of each of NAMES under RAKU, as (verdicts, None), or (None, why) where raku gives no verdict for each name.

    A verdict is "True", "False" or "died: " and the first line of what the
    rule died of, in the order of NAMES. raku takes every argument after
    the program of -e for an argument of the program, even one that begins
    with a hyphen, so each name reaches the rule as it is. raku runs with
    MVM_SPESH_DISABLE=1, without which the verdicts from about the 150th
    name on would be those of $_ as Any.
    """
    try:
        run = subprocess.run([raku, "-e", RULE_PROBE, rule, *names], stdin=subprocess.DEVNULL, capture_output=True,
                             encoding="utf-8", errors="replace", timeout=RULE_PROBE_TIMEOUT,
                             env=dict(os.environ, **{RULE_PROBE_SWITCH: "1"}))
    except subprocess.TimeoutExpired:
        return None, f"raku gave no verdict within {RULE_PROBE_TIMEOUT} s"
    verdicts = run.stdout.splitlines()
    if run.returncode != 0 or len(verdicts) != len(names):
        return None, (f"raku exits with {run.returncode} after {len(verdicts)} verdicts for {len(names)} names: "
                      f"{run.stderr.strip()[:500]!r}")
    return verdicts, None


def check_rule_probe_specializer_off(out_errors):
    """rule_verdicts runs raku with MVM_SPESH_DISABLE=1, which keeps the specializer of MoarVM off.

    From about the 150th name of a run on, the specializer optimizes the
    loop of RULE_PROBE, and $_ inside the EVAL is Any from then on: with
    Rakudo 2026.11, the rule for computer names died on each name from
    there to the end of the run, of "No such method 'chars' for invocant of
    type 'Any'", and check_host_name_rule would have blamed the rule. The
    first name it died on was about the 150th, and which one varied from
    run to run. With the specializer off, each of 1000 names got the
    verdict it gets alone. A run long enough to show the fault takes
    seconds, and where it begins depends on the speed of the machine, so
    the rule this check hands to rule_verdicts asks raku whether the switch
    is set. Where raku is missing, check_host_name_rule skips, and this
    check with it.
    """
    raku = shutil.which("raku")
    if raku is None:
        return
    verdicts, problem = rule_verdicts(raku, f"(%*ENV<{RULE_PROBE_SWITCH}> // '') eq '1'", ["probe"])
    if verdicts != ["True"]:
        out_errors.append(f"❌ rule_verdicts runs raku without {RULE_PROBE_SWITCH}=1 ({problem or verdicts}): from "
                          f"about the 150th name of a run on, the specializer of MoarVM makes $_ inside the EVAL Any, "
                          f"and the check would blame the rule for what it makes of the names.")


def check_host_name_rule(steps, out_errors):
    """The rule for computer names accepts and refuses each name of HOST_NAME_CASES as it should, under the real raku, and the check skips where raku is missing.

    The rule is Raku code, and only raku can tell what it makes of a name:
    a copy of the rule in Python would be a second rule, wrong exactly
    where it differs from the first. raku evaluates the rule as the
    installer does, with the name as $_, and where the two steps carry
    different rules, each is tried. A rule that dies on a name fails as
    well, since the installer would die with it. The container of the CI
    has no raku: neither core nor extra holds it, and Ditana installs
    rakudo-bin from its own repository. So the workflows expect the skip.
    """
    raku = shutil.which("raku")
    if raku is None:
        skip("raku", f"No raku here: skipping the check of which names the rule for computer names in {HOST_NAME} "
             f"accepts.", out_errors)
        return
    rules = sorted({step['extra-validation'] for _, step in host_name_steps(steps) if step.get('extra-validation')})
    names = [name for name, _, _ in HOST_NAME_CASES]
    for rule in rules:
        label = f"The extra-validation of {HOST_NAME}" + (f", {rule!r}," if len(rules) > 1 else "")
        verdicts, problem = rule_verdicts(raku, rule, names)
        if problem:
            out_errors.append(f"❌ {label} could not be tried on the names: {problem}")
            continue
        for (name, accepted, why), verdict in zip(HOST_NAME_CASES, verdicts):
            if verdict.startswith("died:"):
                out_errors.append(f"❌ {label} dies on {name!r}, which {why}: {verdict[len('died:'):].strip()}")
            elif (verdict == "True") != accepted:
                out_errors.append(f"❌ {label} {'refuses' if accepted else 'accepts'} {name!r}, which {why}; it "
                                  f"should {'accept' if accepted else 'refuse'} it.")


print("🔍 Checking the rule for computer names in host-name...")
host_name_errors = []
check_host_name_steps(config.get('installation-steps', []), host_name_errors)
check_host_name_validation_reported(host_name_errors)
check_rule_probe_specializer_off(host_name_errors)
check_host_name_rule(config.get('installation-steps', []), host_name_errors)
for line in host_name_errors:
    print(line)
if host_name_errors:
    errors = True

# ---------------------------------------------------------------------------
# Applications launched from waybar are required to persist beyond its
# lifespan.
#
# waybar 0.15 sends SIGTERM to the process group associated with each click
# command upon module removal, while any application launched via the bar
# remains within waybar's cgroup by default. The script at
# `/usr/lib/ditana/launch` relocates the application out of both.
# ---------------------------------------------------------------------------

WAYBAR_CONFIG = '/etc/skel/.config/waybar/config.jsonc'
# The configuration for niri, which includes the one above.
WAYBAR_NIRI_CONFIG = '/etc/skel/.config/waybar/niri.jsonc'
WAYBAR_STYLE = '/etc/skel/.config/waybar/style.css'
LAUNCH = '/usr/lib/ditana/launch'
OPEN_DISKS = '/usr/lib/ditana/open-disks'
WAYBAR_DISPLAY_SCALE = '/usr/lib/ditana/waybar-display-scale'
WAYBAR_DISPLAY_SCALE_UNIT = '/usr/lib/systemd/user/waybar-display-scale.service'

# Within these modules, the on-click value names one of the module's own
# actions (minimize-raise, close, ...), rather than representing a command.
ACTION_MODULES = {'wlr/taskbar', 'ext/workspaces'}
USER_EVENT_KEY_RE = re.compile(r'on-(click|double-click|triple-click|scroll)')

# The stand-in program, once launched: it reports its pid, then simply remains
# active.
MARKER_SCRIPT = 'echo $$ > "$0"; exec sleep 300'


def repo_path(path):
    return os.path.join("folders", path.lstrip("/"))


def jsonc_loads(text):
    """Parses JSON with // and /* */ comments and trailing commas, as waybar does."""
    out = []
    i, n = 0, len(text)
    in_string = False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == '\\':
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_string = False
            i += 1
        elif c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith('//', i):
            end = text.find('\n', i)
            i = n if end < 0 else end
        elif text.startswith('/*', i):
            end = text.find('*/', i + 2)
            i = n if end < 0 else end + 2
        else:
            if c in '}]':
                k = len(out) - 1
                while k >= 0 and out[k].isspace():
                    k -= 1
                if k >= 0 and out[k] == ',':
                    del out[k]
            out.append(c)
            i += 1
    return json.loads(''.join(out))


def installed_waybar_config(all_settings, workdir):
    """config.jsonc as the installer leaves it.

    Settings may edit the file in their early-chroot-script: the Ditana Assistant
    button is inserted by sed. Those scripts run here against a copy below
    workdir, so the checks see their result, and a script that breaks the JSON
    fails here rather than on a user's machine.
    """
    target = os.path.join(workdir, WAYBAR_CONFIG.lstrip("/"))
    os.makedirs(os.path.dirname(target))
    shutil.copy(repo_path(WAYBAR_CONFIG), target)
    for s in all_settings:
        lines = [l for l in s.get('early-chroot-script', []) if not is_backtick_code(l.strip())]
        if not any(WAYBAR_CONFIG in l for l in lines):
            continue
        script = "\n".join(lines).replace("/etc/skel/", workdir + "/etc/skel/")
        res = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"early-chroot-script of '{s.get('name')}' failed on {WAYBAR_CONFIG}: {res.stderr.strip()}")
    with open(target) as f:
        return jsonc_loads(f.read())


TASKBAR = 'wlr/taskbar'
WINDOW_BUTTONS = 'cffi/niri_window_buttons'
WINDOW_BUTTONS_PACKAGE = 'niri_window_buttons'
# The setting that ships niri.jsonc and installs the module behind its
# taskbar, and the settings it follows.
WAYBAR_NIRI_SETTING = 'install-waybar-niri'
WAYBAR_NIRI_CONDITIONS = ['install-niri', 'install-waybar']

# What the window buttons have to be set to. The rest of their options is a
# matter of taste, or of size (see waybar-display-scale).
WINDOW_BUTTONS_OPTIONS = {
    'module_path': '/usr/lib/waybar/libniri_window_buttons.so',
    'only_current_workspace': True,
    'show_window_titles': False,
    'click_actions': {
        'left_click_unfocused': 'focus-window',
        'left_click_focused': 'focus-window',
        'double_click': 'none',
        'middle_click_unfocused': 'close-window',
        'middle_click_focused': 'close-window',
        'scroll_up': 'none',
        'scroll_down': 'none',
    },
}


def merged_waybar_config(config, included):
    """CONFIG as waybar completes it with INCLUDED, the configuration that it includes.

    An option that both set keeps the value it has in CONFIG; only where both
    values are objects are they merged in turn, the same way
    (Config::mergeConfig in src/config.cpp of waybar 0.16).
    """
    merged = dict(config)
    for key, value in included.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = merged_waybar_config(merged[key], value)
        else:
            merged.setdefault(key, value)
    return merged


def check_niri_waybar_config(all_settings, bar_config, out_errors):
    """Under niri the bar is that of config.jsonc, with the windows of the active workspace alone in place of wlr/taskbar.

    wlr/taskbar shows the windows of every workspace, since the protocol it
    uses tells nothing of workspaces. niri.jsonc sets nothing but the modules
    in the center and the options of the one it puts there, and includes
    config.jsonc for everything else, so that a change of config.jsonc
    reaches both bars: where both files set an option, waybar takes the one
    of niri.jsonc, which would then go on overruling config.jsonc unnoticed.
    The path of the include begins with "~/", since waybar looks for a bare
    file name in the directory it was started in first. A click does no more
    than the options say: without them, the module maximizes the column on a
    left click on the focused window, and the window on a double click.

    config.jsonc remains the configuration for Wayfire, which has no use for
    a module that asks niri for its windows. BAR_CONFIG is config.jsonc as
    installed, with whatever other settings add to it.

    niri.jsonc and the package of the module come with a setting of their
    own, which follows install-waybar and install-niri. The package depends
    on waybar: installed along with niri alone, it brought waybar to a
    system whose answer file left waybar out, and niri showed a bar with
    nothing but the window buttons, since config.jsonc and style.css come
    with install-waybar.
    """
    with open(repo_path(WAYBAR_NIRI_CONFIG)) as f:
        niri_config = jsonc_loads(f.read())
    include = '~' + WAYBAR_CONFIG.removeprefix('/etc/skel')
    if niri_config.get('include') != include:
        out_errors.append(f"❌ {WAYBAR_NIRI_CONFIG} includes {niri_config.get('include')!r}, expected {include!r}.")

    center = bar_config.get('modules-center', [])
    if center.count(TASKBAR) != 1 or WINDOW_BUTTONS in json.dumps(bar_config):
        out_errors.append(f"❌ {WAYBAR_CONFIG}, the configuration for Wayfire, has {center!r} in the center; expected "
                          f"{TASKBAR} there once, and {WINDOW_BUTTONS} nowhere in the file.")
    expected = dict(bar_config, include=niri_config.get('include'))
    expected['modules-center'] = [WINDOW_BUTTONS if module == TASKBAR else module for module in center]
    merged = merged_waybar_config(niri_config, bar_config)
    buttons = merged.pop(WINDOW_BUTTONS, {})
    for key in sorted(set(merged) | set(expected)):
        if merged.get(key) != expected.get(key):
            out_errors.append(f"❌ Under niri, waybar has {key!r} set to {merged.get(key)!r}, expected "
                              f"{expected.get(key)!r}: {WAYBAR_NIRI_CONFIG} may differ from {WAYBAR_CONFIG} only in "
                              f"the taskbar.")
    for option, value in WINDOW_BUTTONS_OPTIONS.items():
        if buttons.get(option) != value:
            out_errors.append(f"❌ {WAYBAR_NIRI_CONFIG} sets {option!r} of {WINDOW_BUTTONS} to "
                              f"{buttons.get(option)!r}, expected {value!r}.")

    owners = [s.get('name') for s in all_settings if WAYBAR_NIRI_CONFIG in s.get('files', [])]
    installers = [s.get('name') for s in all_settings if WINDOW_BUTTONS_PACKAGE in s.get('arch-packages', [])]
    for what, names in ((f"{WAYBAR_NIRI_CONFIG} is shipped", owners), (f"{WINDOW_BUTTONS_PACKAGE} is installed", installers)):
        if names != [WAYBAR_NIRI_SETTING]:
            out_errors.append(f"❌ {what} by {names!r}, expected {WAYBAR_NIRI_SETTING} alone.")
    default = next((s for s in all_settings if s.get('name') == WAYBAR_NIRI_SETTING), {}).get('default-value')
    conjuncts = sorted(part.strip() for part in default[1:-1].split(" AND ")) if is_backtick_code(default) else None
    if conjuncts != WAYBAR_NIRI_CONDITIONS:
        out_errors.append(f"❌ Setting '{WAYBAR_NIRI_SETTING}' has the default-value {default!r}, expected "
                          f"{' AND '.join(WAYBAR_NIRI_CONDITIONS)}: {WINDOW_BUTTONS_PACKAGE} depends on waybar, which "
                          f"an answer file may leave out.")


# The window buttons that the taskbar under niri always has room for, and
# the pixels that niri_window_buttons 0.4.9 takes in addition to its
# buttons, however many there are.
WINDOW_BUTTONS_SHOWN = 4
WINDOW_BUTTONS_EXTRA = 1


def css_rule(css, selector):
    """The declarations of the first rule in CSS whose list of selectors holds SELECTOR, comments left out: a dict of property and value, or None."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
        if selector in (part.strip() for part in selectors.split(",")):
            declarations = (declaration.partition(":") for declaration in body.split(";"))
            return {name.strip(): value.strip() for name, _, value in declarations if value.strip()}
    return None


def css_across(value):
    """What a padding or a margin such as "4px" or "0 2px" adds to a width, left and right, in px; ValueError for a length that is not in px."""
    sizes = []
    for part in value.split():
        if part != "0" and not part.endswith("px"):
            raise ValueError(f"{part} is no length in px")
        sizes.append(int(part.removesuffix("px")))
    right = sizes[1] if len(sizes) > 1 else sizes[0]
    return right + (sizes[3] if len(sizes) == 4 else right)


def check_window_buttons_room(out_errors):
    """The room that style.css keeps for the taskbar under niri holds four window buttons, as the skel sizes them.

    niri_window_buttons, set to fill_available_width, gives way to everything
    else in the bar. With Ditana's launchers on its left, it showed no
    window at all on a laptop 1366 pixels wide, and from the third window on
    next to nothing at 1920 pixels. A button is as wide as its icon, the
    icon_size of niri.jsonc, with the padding and the margin of its rule in
    style.css, so the room changes along with them. The module takes one
    pixel more than its buttons: without it, four windows overflowed the
    room, and the module showed its scroll arrows, which widened the taskbar
    beyond the room, so that GTK put it behind the modules on the right of a
    crowded bar. waybar-display-scale keeps the room in step with the icons
    (see check_display_scale_sizes).
    """
    with open(repo_path(WAYBAR_STYLE)) as f:
        style = f.read()
    with open(repo_path(WAYBAR_NIRI_CONFIG)) as f:
        icon = jsonc_loads(f.read()).get(WINDOW_BUTTONS, {}).get("icon_size")
    button = css_rule(style, ".niri-window-buttons > button") or {}
    room = (css_rule(style, ".modules-center scrolledwindow") or {}).get("min-width")
    try:
        frame = css_across(button.get("padding", "0")) + css_across(button.get("margin", "0"))
        want = WINDOW_BUTTONS_SHOWN * (icon + frame) + WINDOW_BUTTONS_EXTRA
    except (TypeError, ValueError):
        out_errors.append(f"❌ The width of a window button under niri cannot be told from the icon_size {icon!r} in "
                          f"{WAYBAR_NIRI_CONFIG} and the padding and margin {button!r} in {WAYBAR_STYLE}.")
        return
    if room != f"{want}px":
        out_errors.append(f"❌ {WAYBAR_STYLE} keeps {room!r} for the window buttons under niri "
                          f"(.modules-center scrolledwindow), expected {want}px, the room for "
                          f"{WINDOW_BUTTONS_SHOWN} of them.")


def waybar_user_commands(bar_config):
    """(module, key, command) for every command the bar runs on a click or scroll."""
    bars = bar_config if isinstance(bar_config, list) else [bar_config]
    for bar in bars:
        for module, conf in bar.items():
            if not isinstance(conf, dict) or module.split('#')[0] in ACTION_MODULES:
                continue
            for key, value in conf.items():
                if USER_EVENT_KEY_RE.match(key) and isinstance(value, str):
                    yield module, key, value


def check_waybar_launchers(bar_config, shipped_files, out_errors):
    """Every click or scroll command starts its program through launch.

    Without it, a reload of waybar (SIGUSR2, which is also what the waybar.service
    of the package sends on reload), a SIGINT, or the bar's monitor going away
    kills the program; so does stopping the unit waybar runs in. Every absolute
    program path a command names must be shipped by the setting that installs
    the config, so that it exists wherever the button does. That includes a
    Ditana helper named further on in the command, such as one that a command
    starts through "sh -c" after another program.
    """
    for module, key, command in waybar_user_commands(bar_config):
        argv = shlex.split(command)
        if argv[0] != LAUNCH or len(argv) < 2:
            out_errors.append(
                f"❌ waybar '{module}' {key} runs {command!r} directly. Start it through "
                f"'{LAUNCH} ...' so that it survives a reload or restart of waybar.")
            continue
        programs = [p for p in argv[:2] if p.startswith("/")]
        programs += [p for p in DITANA_PROGRAM_RE.findall(command) if p not in programs]
        for program in programs:
            if program not in shipped_files:
                out_errors.append(
                    f"❌ waybar '{module}' {key} runs {program}, which the setting installing "
                    f"{WAYBAR_CONFIG} does not ship.")


DITANA_PROGRAM_RE = re.compile(r"(?<![\w./-])/usr/lib/ditana/[\w.+-]+")


def check_waybar_module_programs(bar_config, shipped_files, out_errors):
    """Every Ditana helper that a module runs for its content is shipped with the config.

    check_waybar_launchers looks at click and scroll commands only, so a helper
    named in "exec" or "exec-if" alone was never checked. A missing one fails
    silently: waybar hides a custom module whose exec-if fails or whose exec
    prints nothing, so the module would never appear on an installed system,
    and nothing would report why.
    """
    bars = bar_config if isinstance(bar_config, list) else [bar_config]
    for bar in bars:
        for module, conf in bar.items():
            if not isinstance(conf, dict):
                continue
            for key in ('exec', 'exec-if'):
                if not isinstance(conf.get(key), str):
                    continue
                for program in DITANA_PROGRAM_RE.findall(conf[key]):
                    if program not in shipped_files:
                        out_errors.append(
                            f"❌ waybar '{module}' {key} names {program}, which the setting installing "
                            f"{WAYBAR_CONFIG} does not ship.")


def check_disk_opens_what_it_shows(bar_config, out_errors):
    """The disk module shows the free space of its "path" (waybar's default is "/").

    Its click has to hand exactly that path to open-disks; otherwise the button
    opens another filesystem than the one its number belongs to.
    """
    bars = bar_config if isinstance(bar_config, list) else [bar_config]
    for bar in bars:
        for module, conf in bar.items():
            if module.split('#')[0] != 'disk' or not isinstance(conf, dict) or 'on-click' not in conf:
                continue
            expected = [LAUNCH, OPEN_DISKS, conf.get('path', '/')]
            if shlex.split(conf['on-click']) != expected:
                out_errors.append(
                    f"❌ waybar '{module}' on-click should be {shlex.join(expected)!r}, the path "
                    f"whose free space it shows, but is {conf['on-click']!r}.")


def check_io_pressure_label_width(bar_config, out_errors):
    """The second line of custom/io-pressure is no longer than that of the disk module beside it.

    A two-line box is as wide as its longer line. The value line of the I/O
    pressure module holds at most "100%", so its label alone sets the width:
    "IO pressure" made the box wider than the "disk space" box next to it,
    although its value needs less room, which is why the label became "IO
    wait". Characters stand in for the rendered width, which depends on the
    font; in Noto Sans, DejaVu Sans, Cantarell and Roboto alike, "IO wait"
    renders narrower than "disk space" and "IO pressure" wider.
    """
    bars = bar_config if isinstance(bar_config, list) else [bar_config]
    for bar in bars:
        io = bar.get('custom/io-pressure')
        disk = bar.get('disk')
        if not isinstance(io, dict) or not isinstance(disk, dict):
            continue
        io_format, disk_format = io.get('format', ''), disk.get('format', '')
        if '\n' not in io_format or '\n' not in disk_format:
            continue
        io_label = io_format.rpartition('\n')[2]
        disk_label = disk_format.rpartition('\n')[2]
        if len(io_label) > len(disk_label):
            out_errors.append(
                f"❌ waybar 'custom/io-pressure' label {io_label!r} is longer than the label {disk_label!r} "
                f"of 'disk' beside it, which makes its box wider than the disk box.")


def wait_for_file(path, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with open(path) as f:
                content = f.read()
            if content.strip():
                return content
        except FileNotFoundError:
            pass
        time.sleep(0.05)
    return None


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    with open(f"/proc/{pid}/stat") as f:
        return f.read().rsplit(')', 1)[1].split()[0] != 'Z'


def marker_pid(content):
    """The pid the stand-in program wrote, or None if its script arrived altered."""
    try:
        return int(content)
    except (TypeError, ValueError):
        return None


def stop_marker(pid):
    if pid is not None:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def check_launch_passes_arguments(workdir, env, mode, out_errors):
    """launch hands its arguments to the program unchanged.

    Blanks, quotes, glob characters, an empty argument and a literal $ have to
    arrive as given, whether launch goes through systemd-run or not.
    """
    result = os.path.join(workdir, f"arguments-{mode}")
    args = ["a b", "", 'c"d', "*", "$HOME"]
    subprocess.run([repo_path(LAUNCH), "sh", "-c", 'printf "%s|" "$@" > "$0.tmp" && mv "$0.tmp" "$0"', result] + args,
                   env=env, check=True)
    got = wait_for_file(result)
    if got != "|".join(args) + "|":
        out_errors.append(f"❌ launch ({mode}) passed the arguments {args!r} on as {got!r}.")


def check_launch_leaves_process_group(workdir, env, mode, out_errors):
    """What waybar's module teardown does to a click command.

    waybar runs the command with /bin/sh in a process group of its own and later
    sends SIGTERM to that group. The group is kept alive here by the shell that
    ran launch, so the SIGTERM has something to hit; the launched program has to
    be in a session of its own and survive it.
    """
    pidfile = os.path.join(workdir, f"marker-pgid-{mode}")
    on_click = f"{shlex.quote(repo_path(LAUNCH))} sh -c {shlex.quote(MARKER_SCRIPT)} {shlex.quote(pidfile)}; exec sleep 300"
    bar = subprocess.Popen(["/bin/sh", "-c", on_click], env=env, process_group=0)
    pid = None
    try:
        content = wait_for_file(pidfile)
        if content is None:
            out_errors.append(f"❌ launch ({mode}) did not start the program within 10 s.")
            return
        pid = marker_pid(content)
        if pid is None:
            out_errors.append(f"❌ launch ({mode}) altered the program's script: it wrote {content!r}, not its pid.")
            return
        if os.getsid(pid) != pid:
            out_errors.append(f"❌ launch ({mode}) left the program in session {os.getsid(pid)} instead of its own.")
        os.killpg(bar.pid, signal.SIGTERM)
        bar.wait(timeout=10)
        time.sleep(0.2)
        if not process_alive(pid):
            out_errors.append(f"❌ launch ({mode}): the program died with the process group of its caller.")
    finally:
        stop_marker(pid)
        if bar.poll() is None:
            bar.kill()
            bar.wait()


def check_launch_leaves_cgroup(workdir, out_errors):
    """What stopping the unit that holds waybar does: systemd kills its whole cgroup.

    Here the caller runs in a transient scope of its own, which is then stopped.
    The launched program has to keep running, in an app-ditana-<program>-<random>
    scope that ends with the graphical session.
    """
    pidfile = os.path.join(workdir, "marker-cgroup")
    unit = f"ditana-validate-bar-{os.getpid()}-{secrets.token_hex(4)}.scope"
    on_click = f"{shlex.quote(repo_path(LAUNCH))} sh -c {shlex.quote(MARKER_SCRIPT)} {shlex.quote(pidfile)}; exec sleep 300"
    bar = subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", "--collect", "--expand-environment=no",
                            f"--unit={unit}", "--", "/bin/sh", "-c", on_click], process_group=0)
    pid = None
    try:
        content = wait_for_file(pidfile)
        if content is None:
            out_errors.append("❌ launch (scope) did not start the program within 10 s.")
            return
        pid = marker_pid(content)
        if pid is None:
            out_errors.append(f"❌ launch (scope) altered the program's script: it wrote {content!r}, not its pid.")
            return
        subprocess.run(["systemctl", "--user", "stop", unit], check=True)
        bar.wait(timeout=10)
        time.sleep(0.2)
        if not process_alive(pid):
            out_errors.append("❌ launch (scope): the program died when the unit of its caller was stopped.")
            return
        with open(f"/proc/{pid}/cgroup") as f:
            scope = f.read().strip().rsplit("/", 1)[1]
        if not re.fullmatch(r"app-ditana-sh-[0-9a-f]{8}\.scope", scope):
            out_errors.append(f"❌ launch (scope) put the program into {scope!r}, not app-ditana-sh-<random>.scope.")
            return
        part_of = subprocess.run(["systemctl", "--user", "show", "-p", "PartOf", "--value", scope],
                                 capture_output=True, text=True).stdout.split()
        if "graphical-session.target" not in part_of:
            out_errors.append(f"❌ launch (scope): {scope} is not PartOf=graphical-session.target.")
    finally:
        stop_marker(pid)
        if bar.poll() is None:
            bar.kill()
            bar.wait()
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)


def user_manager_reachable():
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.exists(os.path.join(runtime_dir, "systemd", "private")) and shutil.which("systemd-run")


OPEN_DISKS_STUBS = {
    "findmnt": '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB_LOG_FINDMNT"\n'
               '[ "$STUB_FINDMNT_STATUS" = 0 ] || exit "$STUB_FINDMNT_STATUS"\n'
               'case "$*" in *FSTYPE*) echo "$STUB_FSTYPE" ;; *SOURCE*) echo "$STUB_SOURCE" ;; esac\n',
    "gnome-disks": '#!/bin/sh\nprintf "%s\\0" gnome-disks "$@"\nexit "$STUB_GNOME_DISKS_STATUS"\n',
    "xdg-terminal-exec": '#!/bin/sh\nprintf "%s\\0" xdg-terminal-exec "$@"\n',
    "notify-send": '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB_LOG_NOTIFY"\n',
    "systemd-cat": '#!/bin/sh\nprio=info\n'
                   'while [ $# -gt 0 ]; do [ "$1" = -p ] && prio=$2; shift; done\n'
                   'while IFS= read -r line; do printf "%s %s\\n" "$prio" "$line" >> "$STUB_LOG_JOURNAL"; done\n',
}


def read_lines(path):
    try:
        with open(path) as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def open_disks_run(workdir, path, fstype="", source="", findmnt_status=0, gnome_disks_status=0, without=()):
    """Runs open-disks against stubs, with nothing but the stubs and bash on its PATH.

    The closed PATH keeps the checks from ever opening GNOME Disks, a terminal or
    a notification on the machine that runs them, and makes a program missing
    from the stubs (`without`) really missing. Returns the findmnt targets it
    asked about, the argv of the program it started, its exit status, the
    notifications it sent and the journal lines it wrote as "priority message".
    """
    stubs = tempfile.mkdtemp(dir=workdir)
    for name, body in OPEN_DISKS_STUBS.items():
        if name in without:
            continue
        with open(os.path.join(stubs, name), "w") as f:
            f.write(body)
        os.chmod(os.path.join(stubs, name), 0o755)
    os.symlink(shutil.which("bash"), os.path.join(stubs, "bash"))
    logs = {name: os.path.join(stubs, f"{name}.log") for name in ("findmnt", "notify", "journal")}
    env = dict(os.environ, PATH=stubs,
               STUB_LOG_FINDMNT=logs["findmnt"], STUB_LOG_NOTIFY=logs["notify"], STUB_LOG_JOURNAL=logs["journal"],
               STUB_FSTYPE=fstype, STUB_SOURCE=source,
               STUB_FINDMNT_STATUS=str(findmnt_status), STUB_GNOME_DISKS_STATUS=str(gnome_disks_status))
    res = subprocess.run([repo_path(OPEN_DISKS), path], env=env, capture_output=True, text=True)
    return {
        "targets": {line.split("-T ", 1)[1].strip() for line in read_lines(logs["findmnt"]) if "-T " in line},
        "argv": res.stdout.split("\0")[:-1],
        "status": res.returncode,
        "notifications": read_lines(logs["notify"]),
        "journal": read_lines(logs["journal"]),
    }


def some_block_device():
    """A block device node of the machine running the checks, or None."""
    for name in sorted(os.listdir("/dev")):
        path = os.path.join("/dev", name)
        try:
            if stat.S_ISBLK(os.stat(path).st_mode):
                return path
        except OSError:
            pass
    return None


def check_open_disks(workdir, out_errors):
    """open-disks opens the storage behind a path: waybar's disk button, Thunar's disk action.

    On ZFS the mount source is a dataset, which GNOME Disks cannot show; the
    terminal lists that dataset (its AVAIL is the free space in the bar) and its
    pool, which is the first component of the dataset name. The file system type
    decides, not whether the source looks like a device path: the root of the
    live ISO is an overlay whose source is a bare word, and that is no pool.
    A path that is itself a block device goes to GNOME Disks as it is, as it did
    in open-disk-manager, which open-disks replaced.
    """
    cases = [
        ("/", "zfs", "ditana-root/ROOT/default", ["sh", "ditana-root/ROOT/default", "ditana-root"]),
        ("/", "zfs", "tank", ["sh", "tank", "tank"]),
        ("/home", "btrfs", "/dev/nvme0n1p2", ["gnome-disks", "--block-device=/dev/nvme0n1p2"]),
        ("/", "overlay", "airootfs", ["gnome-disks"]),
    ]
    for path, fstype, source, expected in cases:
        run = open_disks_run(workdir, path, fstype, source)
        label = f"open-disks {path} on {fstype} ({source})"
        argv = run["argv"]
        if run["targets"] != {path}:
            out_errors.append(f"❌ {label} asked findmnt about {sorted(run['targets'])} instead of {path!r}.")
        if fstype == "zfs":
            if argv[:3] != ["xdg-terminal-exec", "sh", "-c"] or argv[4:] != expected:
                out_errors.append(f"❌ {label} ran {argv!r}; expected a terminal for {expected[1:]}.")
            elif 'zfs list -o name,used,avail,refer,mountpoint "$1"' not in argv[3]:
                out_errors.append(f"❌ {label} does not list the AVAIL of the dataset itself.")
        elif argv != expected:
            out_errors.append(f"❌ {label} ran {argv!r} instead of {expected!r}.")
        if run["status"] != 0 or run["notifications"] or any(l.startswith("err ") for l in run["journal"]):
            out_errors.append(f"❌ {label} reported a failure: exit {run['status']}, "
                              f"notifications {run['notifications']!r}, journal {run['journal']!r}.")

    device = some_block_device()
    if device is None:
        skip("block-device", "No block device node in /dev here: skipping the block-device case of open-disks.",
             out_errors)
    else:
        run = open_disks_run(workdir, device)
        if run["argv"] != ["gnome-disks", f"--block-device={device}"] or run["targets"]:
            out_errors.append(f"❌ open-disks {device} (a block device) ran {run['argv']!r} after asking findmnt "
                              f"about {sorted(run['targets'])}; expected GNOME Disks on the device itself.")


def check_open_disks_reports_failures(workdir, out_errors):
    """A failure of open-disks shows up as a notification and in the journal.

    waybar and Thunar both start open-disks without a terminal, so an error on
    stderr goes unseen and the click seems to do nothing. open-disk-manager, which
    open-disks replaced, showed a zenity dialog in these cases; zenity comes only
    with XFCE, while libnotify comes with every Ditana desktop. GNOME Disks
    prints a device it cannot look up only on stderr and exits with 1.
    """
    cases = [
        ("no filesystem holds the path",
         dict(path="/gone", findmnt_status=1), []),
        ("GNOME Disks fails",
         dict(path="/home", fstype="btrfs", source="/dev/nvme0n1p2", gnome_disks_status=1),
         ["gnome-disks", "--block-device=/dev/nvme0n1p2"]),
        ("no terminal for a ZFS dataset",
         dict(path="/", fstype="zfs", source="tank", without=("xdg-terminal-exec",)), []),
    ]
    for label, kwargs, expected_argv in cases:
        run = open_disks_run(workdir, **kwargs)
        if run["argv"] != expected_argv:
            out_errors.append(f"❌ open-disks, {label}: ran {run['argv']!r}, expected {expected_argv!r}.")
        if run["status"] != 1:
            out_errors.append(f"❌ open-disks, {label}: exit status {run['status']}, expected 1.")
        if len(run["notifications"]) != 1:
            out_errors.append(f"❌ open-disks, {label}: sent {run['notifications']!r} instead of one notification.")
        if not any(l.startswith("err ") for l in run["journal"]):
            out_errors.append(f"❌ open-disks, {label}: wrote no error to the journal ({run['journal']!r}).")


THUNAR_ACTIONS = '/etc/skel/.config/Thunar/uca.xml'


def check_thunar_actions(all_settings, out_errors):
    """Every program that a Thunar custom action calls by its path is shipped with the actions.

    To the other checks uca.xml is only data: none of them would notice an action
    that keeps calling a script after the script is gone, as open-disk-manager
    went when the disk action moved to open-disks.
    """
    owner = next((s for s in all_settings if THUNAR_ACTIONS in s.get('files', [])), None)
    if owner is None:
        out_errors.append(f"❌ No setting ships {THUNAR_ACTIONS}.")
        return
    for action in ET.parse(repo_path(THUNAR_ACTIONS)).getroot().iter("action"):
        argv = shlex.split(action.findtext("command") or "")
        if argv and argv[0].startswith("/") and argv[0] not in owner['files']:
            out_errors.append(f"❌ Thunar action '{action.findtext('name')}' runs {argv[0]}, "
                              f"which '{owner['name']}' does not ship.")


# The arguments of a process that stands in for a running waybar. The process
# is Python, which takes -c as well, with code where waybar takes a file.
WAYBAR_STAND_IN_ARGS = ["-c", "import time; time.sleep(300)"]


@contextlib.contextmanager
def waybar_stand_in():
    """A process whose command line reads "waybar" and WAYBAR_STAND_IN_ARGS; gives its pid."""
    process = subprocess.Popen(["waybar"] + WAYBAR_STAND_IN_ARGS, executable=sys.executable, stdin=subprocess.DEVNULL)
    try:
        yield process.pid
    finally:
        process.kill()
        process.wait()


def restart_waybar_calls(uwsm_session, waybar_pid):
    """Runs restart_waybar from waybar-display-scale against stubs that record each call, its arguments separated by "|".

    The script's own LAUNCH assignment comes along, with DITANA_LAUNCH_BIN
    unset, so that the stub answers only to the default path of launch.
    pgrep finds the process WAYBAR_PID until pkill has been called. Unless it
    is asked for the processes of this user alone, it finds one with another
    command line first, as it would the waybar of another user.
    """
    with open(repo_path(WAYBAR_DISPLAY_SCALE)) as f:
        script = f.read()
    match = re.search(r"^restart_waybar\(\) \{$.*?^\}$", script, re.M | re.S)
    launch = re.search(r"^LAUNCH=.*$", script, re.M)
    if match is None or launch is None:
        return None
    stubs = """
calls=()
record() { local IFS='|'; calls+=("$*"); }
log() { :; }
systemctl() { return 1; }
running=1
pgrep() { if [[ " $* " != *" -u $EUID "* ]]; then echo OTHER_PID; else (( running )) && echo WAYBAR_PID; fi; }
pkill() { record pkill "$@"; running=0; }
sleep() { :; }
setsid() { record setsid "$@"; }
uwsm() { if [[ $1 == check ]]; then return UWSM_CHECK; fi; record uwsm "$@"; }
/usr/lib/ditana/launch() { record launch "$@"; }
"""
    for name, value in (("UWSM_CHECK", "0" if uwsm_session else "1"), ("WAYBAR_PID", str(waybar_pid)),
                        ("OTHER_PID", str(os.getpid()))):
        stubs = stubs.replace(name, value)
    env = {k: v for k, v in os.environ.items() if k != "DITANA_LAUNCH_BIN"}
    res = subprocess.run(["bash", "-c", stubs + launch.group(0) + "\n" + match.group(0)
                          + '\nrestart_waybar\nprintf "%s\\n" "${calls[@]}"'],
                         env=env, capture_output=True, text=True)
    return res.stdout.splitlines()


def check_display_scale_respawn(out_errors):
    """waybar-display-scale respawns waybar outside its own service.

    Without a uwsm session it used to run `setsid -f waybar`. That left waybar,
    and everything later started from its bar, inside waybar-display-scale.service;
    `pkill waybar` also matches the script, whose process name is
    "waybar-display-", so systemd stopped the service and killed the whole cgroup
    with it. With a uwsm session, `uwsm app -t service` already gave waybar a unit
    of its own.

    waybar comes back with the arguments it was running with, each as it was,
    blanks included. niri starts it with -c on niri.jsonc; started again
    without it, it would show config.jsonc, whose taskbar lists the windows of
    every workspace, from the first change of a display until the next login.
    The arguments are those of this user's waybar: another user who is logged
    in as well may run one, whose -c names a file in the other home directory.
    Where the process is gone by the time the script looks at its command line,
    a plain waybar is what is left to start.
    """
    starts = {False: ["launch"], True: ["uwsm", "app", "-t", "service", "--"]}
    with waybar_stand_in() as pid:
        cases = [(uwsm_session, pid, WAYBAR_STAND_IN_ARGS) for uwsm_session in starts]
        # No pid is as high as this one (PID_MAX_LIMIT in the kernel).
        cases += [(uwsm_session, 1 << 22, []) for uwsm_session in starts]
        for uwsm_session, waybar_pid, args in cases:
            calls = restart_waybar_calls(uwsm_session, waybar_pid)
            if calls is None:
                out_errors.append(f"❌ {WAYBAR_DISPLAY_SCALE} has no restart_waybar() or no LAUNCH= to check.")
                return
            expected = ["pkill|-x|waybar", "|".join(starts[uwsm_session] + ["waybar"] + args)]
            if calls != expected:
                out_errors.append(f"❌ {WAYBAR_DISPLAY_SCALE} restarts waybar ({'with' if uwsm_session else 'without'} "
                                  f"a uwsm session, waybar running with {args!r}) by {calls!r}, expected {expected!r}.")


def check_display_scale_restarts(out_errors):
    """waybar-display-scale.service comes back after a SIGTERM.

    `pkill waybar` kills the script as well (its process name is
    "waybar-display-"). systemd counts SIGTERM as a clean exit, so with
    Restart=on-failure the scaling stayed off until the next login.
    """
    with open(repo_path(WAYBAR_DISPLAY_SCALE_UNIT)) as f:
        restart = [l.split("=", 1)[1].strip() for l in f if l.startswith("Restart=")]
    if restart != ["always"]:
        out_errors.append(f"❌ {WAYBAR_DISPLAY_SCALE_UNIT} has Restart={restart}, expected always.")


print("🔍 Checking that programs started from waybar outlive it...")
waybar_errors = []
waybar_setting = next((s for s in settings if WAYBAR_CONFIG in s.get('files', [])), None)
with tempfile.TemporaryDirectory() as workdir:
    if waybar_setting is None:
        waybar_errors.append(f"❌ No setting ships {WAYBAR_CONFIG}.")
    else:
        try:
            bar_config = installed_waybar_config(settings, workdir)
        except (RuntimeError, ValueError) as e:
            waybar_errors.append(f"❌ {WAYBAR_CONFIG} as installed cannot be read: {e}")
        else:
            check_waybar_launchers(bar_config, set(waybar_setting['files']), waybar_errors)
            check_waybar_module_programs(bar_config, set(waybar_setting['files']), waybar_errors)
            check_disk_opens_what_it_shows(bar_config, waybar_errors)
            check_io_pressure_label_width(bar_config, waybar_errors)
            check_niri_waybar_config(settings, bar_config, waybar_errors)
            check_window_buttons_room(waybar_errors)

    no_user_manager = os.path.join(workdir, "no-user-manager")
    os.mkdir(no_user_manager)
    setsid_env = dict(os.environ, XDG_RUNTIME_DIR=no_user_manager)
    check_launch_passes_arguments(workdir, setsid_env, "setsid", waybar_errors)
    check_launch_leaves_process_group(workdir, setsid_env, "setsid", waybar_errors)
    if user_manager_reachable():
        check_launch_passes_arguments(workdir, os.environ, "scope", waybar_errors)
        check_launch_leaves_process_group(workdir, os.environ, "scope", waybar_errors)
        check_launch_leaves_cgroup(workdir, waybar_errors)
    else:
        skip("user-manager", "No systemd user manager here: skipping the scope checks of launch.", waybar_errors)

    check_open_disks(workdir, waybar_errors)
    check_open_disks_reports_failures(workdir, waybar_errors)

check_display_scale_respawn(waybar_errors)
check_display_scale_restarts(waybar_errors)

for line in waybar_errors:
    print(line)
if waybar_errors:
    errors = True

# ---------------------------------------------------------------------------
# The waybar helper responsible for I/O pressure ensures compliance with the
# output contract required by waybar.
#
# waybar 0.15 handles only the first line output by a custom module, retains the
# module's previous visual state if that line is not valid JSON, and hides the
# module when no output appears or when the exit status is not 0. The helper
# produces one line formatted as {"text", "tooltip", "class"}, where class is
# given as a list: nothing beneath WARM, ["warm", "warm-N"] for N ranging from 1
# to 5 up to HOT, and ["hot"] from HOT onward.
# ---------------------------------------------------------------------------

IO_PRESSURE = '/usr/lib/ditana/waybar-io-pressure'

# The duration a helper is allowed to take before a check considers it
# stalled. Checks put a FIFO in place of a file that a helper may open
# just once; attempting to open it a second time results in a block, and
# this timeout converts that block into a failure.
HELPER_TIMEOUT = 5


def write_file(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def make_fifo(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.mkfifo(path)


def serve_once(fifo, content):
    """Hands CONTENT to the first reader of FIFO and then stops.

    A second open of the FIFO finds no writer and blocks until the helper's
    timeout, which is how the checks notice a file that was read twice.
    """
    def serve():
        try:
            with open(fifo, "w") as f:
                f.write(content)
        except OSError:
            pass
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


def release_fifo(fifo):
    """Lets a writer that is still waiting for a reader of FIFO finish."""
    try:
        os.close(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))
    except OSError:
        pass


def run_helper(path, args, env):
    """Runs a helper; returns its CompletedProcess, or None when it got stuck.

    A helper that cannot be started at all, because it is missing or lacks its
    executable bit, ends as it would under a shell: exit status 127 or 126,
    with the reason on stderr. Every check then reports it as a failure of its
    own, and the checks after it still run.
    """
    command = [repo_path(path)] + args
    try:
        return subprocess.run(command, env=dict(os.environ, **env),
                              capture_output=True, timeout=HELPER_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    except OSError as e:
        status = 127 if isinstance(e, FileNotFoundError) else 126
        return subprocess.CompletedProcess(command, status, b"", f"cannot be run: {e}".encode())


HIDDEN = "hidden"


def module_output(label, res, out_errors):
    """What waybar makes of a helper's run.

    Returns the parsed JSON object, HIDDEN when waybar would hide the module
    (no output and exit status 0), or None after reporting a broken contract.
    """
    if res is None:
        out_errors.append(f"❌ {label}: did not finish within {HELPER_TIMEOUT} s.")
        return None
    if res.returncode != 0:
        out_errors.append(f"❌ {label}: exit status {res.returncode}, which hides the module "
                          f"(stderr {res.stderr!r}).")
        return None
    if res.stdout == b"":
        return HIDDEN
    try:
        stdout = res.stdout.decode("utf-8")
    except UnicodeDecodeError:
        out_errors.append(f"❌ {label}: output is not UTF-8: {res.stdout!r}.")
        return None
    if not stdout.endswith("\n") or "\n" in stdout[:-1]:
        out_errors.append(f"❌ {label}: output is not exactly one line: {stdout!r}.")
        return None
    try:
        out = json.loads(stdout)
    except ValueError as e:
        out_errors.append(f"❌ {label}: output is not valid JSON ({e}): {stdout!r}.")
        return None
    if (not isinstance(out, dict) or set(out) != {"text", "tooltip", "class"}
            or not isinstance(out["text"], str) or not isinstance(out["tooltip"], str)
            or not isinstance(out["class"], list) or not all(isinstance(c, str) for c in out["class"])):
        out_errors.append(f"❌ {label}: output is not {{text, tooltip, class: [...]}}: {stdout!r}.")
        return None
    return out


def expect_module(label, res, text, classes, out_errors):
    """The module shows TEXT with CLASSES; returns the output for further checks, or None."""
    out = module_output(label, res, out_errors)
    if out is None:
        return None
    if out == HIDDEN:
        out_errors.append(f"❌ {label}: printed nothing, which hides the module; expected {text!r}.")
        return None
    if out["text"] != text or out["class"] != classes:
        out_errors.append(f"❌ {label}: shows {out['text']!r} with class {out['class']!r}, "
                          f"expected {text!r} with {classes!r}.")
    return out


def expect_hidden(label, res, out_errors):
    out = module_output(label, res, out_errors)
    if out is not None and out != HIDDEN:
        out_errors.append(f"❌ {label}: shows {out!r}, expected nothing (module hidden).")


# -- waybar-io-pressure -----------------------------------------------------

def psi_content(some_avg10="0.00", full_avg10="0.00"):
    """The two lines of /proc/pressure/io in the kernel's format."""
    return (f"some avg10={some_avg10} avg60=0.72 avg300=0.36 total=12186311315\n"
            f"full avg10={full_avg10} avg60=0.50 avg300=0.20 total=11073845828\n")


def io_root(workdir, content):
    root = tempfile.mkdtemp(dir=workdir)
    if content is not None:
        write_file(os.path.join(root, "proc/pressure/io"), content)
    return root


def io_run(root, args=("--warm", "20", "--hot", "50"), env=None):
    return run_helper(IO_PRESSURE, list(args), dict(env or {}, DITANA_PROC_ROOT=root))


def check_io_thresholds(workdir, out_errors):
    """The tint starts at WARM, climbs to warm-5 just below HOT, and turns red at HOT.

    The thresholds apply to the rounded percentage that is shown, so 19.50 is
    already WARM and 49.50 already HOT.
    """
    cases = [
        ("19.49", "19%", []),
        ("19.50", "20%", ["warm", "warm-1"]),
        ("35.00", "35%", ["warm", "warm-3"]),     # 1 + 15 * 5 / 30
        ("49.49", "49%", ["warm", "warm-5"]),
        ("49.50", "50%", ["hot"]),
        ("100.00", "100%", ["hot"]),
    ]
    for avg10, text, classes in cases:
        expect_module(f"waybar-io-pressure at some avg10={avg10}",
                      io_run(io_root(workdir, psi_content(avg10))), text, classes, out_errors)


def check_io_rounding(workdir, out_errors):
    """some avg10 is rounded half up to a whole percent, from its two decimals."""
    cases = [("19.49", "19%"), ("19.50", "20%"), ("0.00", "0%"), ("0.49", "0%"), ("0.50", "1%"),
             ("7.05", "7%"), ("99.50", "100%")]
    for avg10, text in cases:
        out = module_output(f"waybar-io-pressure rounding {avg10}",
                            io_run(io_root(workdir, psi_content(avg10)), ("--warm", "200", "--hot", "300")),
                            out_errors)
        if out not in (None, HIDDEN) and out["text"] != text:
            out_errors.append(f"❌ waybar-io-pressure shows some avg10={avg10} as {out['text']!r}, expected {text!r}.")


def check_io_tooltip(workdir, out_errors):
    """The tooltip shows all six averages as the kernel gives them, what the value means, its source, and the thresholds.

    The label in the bar says "IO wait", which a reader may take for the iowait
    share that top shows as "wa", a different measure; the tooltip names the
    kernel interface the value comes from, whose documentation explains the
    "some" and "full" rows.
    """
    out = expect_module("waybar-io-pressure tooltip", io_run(io_root(workdir, psi_content("0.01", "0.00"))),
                        "0%", [], out_errors)
    if out is None:
        return
    lines = out["tooltip"].split("\n")
    expected = [(0, "some  0.01 %  0.72 %  0.36 %   (10 s / 60 s / 5 min)"),
                (1, "full  0.00 %  0.50 %  0.20 %"),
                (len(lines) - 1, "tint from 20 %, red from 50 %")]
    for index, line in expected:
        if len(lines) < 3 or lines[index] != line:
            out_errors.append(f"❌ waybar-io-pressure tooltip {lines!r} lacks line {index} {line!r}.")
            break
    if "at least one task waited for I/O" not in out["tooltip"]:
        out_errors.append(f"❌ waybar-io-pressure tooltip does not say what the value means: {out['tooltip']!r}.")
    if "Source: pressure stall information (PSI) in /proc/pressure/io" not in lines:
        out_errors.append(f"❌ waybar-io-pressure tooltip does not name its source: {out['tooltip']!r}.")


def check_io_hidden(workdir, out_errors):
    """Without usable pressure stall information, the helper prints nothing and the module is hidden.

    A kernel built without PSI, or booted with psi=0, has no /proc/pressure. The
    directory in place of the file makes read() fail, which is what a file that
    cannot be read does.
    """
    unreadable = io_root(workdir, None)
    os.makedirs(os.path.join(unreadable, "proc/pressure/io"))
    cases = [
        ("no PSI", io_root(workdir, None)),
        ("unreadable", unreadable),
        ("empty", io_root(workdir, "")),
        ("garbage", io_root(workdir, "garbage\n")),
        ("no full line", io_root(workdir, psi_content().split("\n")[0] + "\n")),
        ("decimal comma", io_root(workdir, psi_content("19,24"))),
        ("one decimal", io_root(workdir, psi_content("19.2"))),
    ]
    for label, root in cases:
        expect_hidden(f"waybar-io-pressure, {label}", io_run(root), out_errors)


def check_io_reads_once(workdir, out_errors):
    """/proc/pressure/io is opened once per call.

    Every read makes the kernel collect the stall times of all CPUs. The file is
    a FIFO here that serves one reader: a second open blocks until the timeout.
    """
    root = io_root(workdir, None)
    fifo = os.path.join(root, "proc/pressure/io")
    make_fifo(fifo)
    serve_once(fifo, psi_content("21.00"))
    try:
        expect_module("waybar-io-pressure reading the file once", io_run(root), "21%", ["warm", "warm-1"], out_errors)
    finally:
        release_fifo(fifo)


def check_io_arguments(workdir, out_errors):
    """A wrong argument ends with the usage and exit status 2.

    The thresholds must be whole numbers with WARM below HOT. The checks run on
    a machine that has something to show, so that the exit status is not
    mistaken for a hidden module.
    """
    root = io_root(workdir, psi_content())
    bad = [
        ["--warm"],
        ["--hot"],
        ["--warm", ""],
        ["--warm", "x", "--hot", "70"],
        ["--warm", "6.5", "--hot", "70"],
        ["--warm", "6,5", "--hot", "70"],
        ["--warm", "-5", "--hot", "70"],
        ["--warm", "70", "--hot", "65"],
        ["--warm", "70", "--hot", "70"],
        ["--warm", "90"],                      # beyond the default HOT
        ["--cold", "5"],
        ["65", "70"],
        ["--warm", "65", "--hot", "70", "extra"],
    ]
    for args in bad:
        res = io_run(root, args)
        if res is None or res.returncode != 2 or res.stdout or b"usage:" not in res.stderr:
            out_errors.append(f"❌ waybar-io-pressure {args!r}: expected the usage and exit status 2, got "
                              f"{None if res is None else (res.returncode, res.stdout, res.stderr)!r}.")
    if module_output("waybar-io-pressure without arguments", io_run(root, []), out_errors) in (None, HIDDEN):
        out_errors.append("❌ waybar-io-pressure without arguments does not show the module with its default thresholds.")


def german_locales():
    """The German locales installed here, as {character set: locale name}.

    `locale charmap` names the character set a locale really uses; for a locale
    that is not installed it complains on stderr and falls back to ASCII.
    """
    found = {}
    for name in ("de_DE.UTF-8", "de_DE.ISO-8859-1", "de_DE", "de_DE@euro"):
        try:
            res = subprocess.run(["locale", "charmap"], env=dict(os.environ, LC_ALL=name),
                                 capture_output=True, text=True)
        except FileNotFoundError:
            return {}
        charmap = res.stdout.strip()
        if res.returncode == 0 and not res.stderr and charmap in ("UTF-8", "ISO-8859-1", "ISO-8859-15"):
            found.setdefault(charmap, name)
    return found


def check_io_locale(workdir, out_errors):
    """A German locale does not change the output.

    In a German locale the decimal separator is a comma: bash's printf %.1f then
    rejects "19.24", prints 19,0 and exits with 1, which hides the module. The
    helper uses integer arithmetic only; this pins that down in every German
    locale installed here.
    """
    wanted = german_locales()
    if not wanted:
        skip("german-locale", "No German locale here: skipping the locale checks of waybar-io-pressure.", out_errors)
        return
    root = io_root(workdir, psi_content("29.72"))
    reference = io_run(root, env={"LC_ALL": "C"})
    if module_output("waybar-io-pressure in the C locale", reference, out_errors) in (None, HIDDEN):
        return
    for locale_name in wanted.values():
        res = io_run(root, env={"LC_ALL": locale_name})
        if res is None or res.returncode != 0 or res.stdout != reference.stdout:
            out_errors.append(f"❌ waybar-io-pressure with LC_ALL={locale_name} printed "
                              f"{None if res is None else (res.returncode, res.stdout)!r}, "
                              f"in the C locale {reference.stdout!r}.")


def check_io_locale_arguments(workdir, out_errors):
    """A German locale does not let a character that is no ASCII digit through as a threshold.

    In a German locale the range [0-9] of a bash regular expression also matches
    characters such as ², while the arithmetic that follows accepts only ASCII
    digits. Its error does not stop the script: the threshold kept its default
    and the module was shown, where a wrong argument must end in the usage.
    Each argument is passed in the character set of the locale under test, as a
    shell running in it would pass it.
    """
    wanted = german_locales()
    if not wanted:
        skip("german-locale", "No German locale here: skipping the locale checks of the arguments of "
             "waybar-io-pressure.", out_errors)
        return
    root = io_root(workdir, psi_content())
    for charmap, locale_name in wanted.items():
        for args in (["--warm", "²"], ["--hot", "7²"]):
            res = io_run(root, [a.encode(charmap) for a in args], {"LC_ALL": locale_name})
            if res is None or res.returncode != 2 or res.stdout or b"usage:" not in res.stderr:
                out_errors.append(f"❌ waybar-io-pressure {args!r} with LC_ALL={locale_name}: expected the usage "
                                  f"and exit status 2, got "
                                  f"{None if res is None else (res.returncode, res.stdout, res.stderr)!r}.")


def check_waybar_helpers(out_errors):
    with tempfile.TemporaryDirectory() as workdir:
        check_io_thresholds(workdir, out_errors)
        check_io_rounding(workdir, out_errors)
        check_io_tooltip(workdir, out_errors)
        check_io_hidden(workdir, out_errors)
        check_io_reads_once(workdir, out_errors)
        check_io_arguments(workdir, out_errors)
        check_io_locale(workdir, out_errors)
        check_io_locale_arguments(workdir, out_errors)


print("🔍 Checking the waybar helper for I/O pressure...")
helper_errors = []
check_waybar_helpers(helper_errors)
for line in helper_errors:
    print(line)
if helper_errors:
    errors = True

# ---------------------------------------------------------------------------
# The waybar module responsible for niri's workspaces and its associated
# rename dialog.
#
# waybar-niri-workspaces runs the way waybar runs a custom module and reads
# the event stream from a stand-in representing niri's socket, which mimics
# niri's behaviour. Every line it produces must comply with waybar's contract
# for a custom module, which module_output above checks. rename-niri-workspace
# runs with stand-ins for niri and rofi on a PATH containing only those,
# python3, and sh, guaranteeing that no check can rename a workspace or open a
# dialog on the machine where it runs.
# ---------------------------------------------------------------------------

NIRI_WORKSPACES = '/usr/lib/ditana/waybar-niri-workspaces'
RENAME_WORKSPACE = '/usr/lib/ditana/rename-niri-workspace'
WORKSPACES_MODULE = 'custom/workspaces'
RENAME_HINT = "An empty name removes the name."
RENAME_KEEP_HINT = "An empty field keeps the name."

# The duration a check waits for a line that the helper must not print. A line
# printed by mistake follows its event within milliseconds.
QUIET_PERIOD = 0.3

TIMED_OUT = "timed out"


def niri_workspace(workspace_id, idx, output="DP-1", name=None, active=False, focused=False, urgent=False):
    """A workspace as niri reports it."""
    return {"id": workspace_id, "idx": idx, "name": name, "output": output, "is_urgent": urgent,
            "is_active": active, "is_focused": focused, "active_window_id": None}


def niri_window(window_id, workspace_id, app_id="kitty", title="", column=1, row=1, floating=False):
    """A window as niri reports it; COLUMN and ROW are its place in the scrolling layout, which a floating window lacks."""
    return {"id": window_id, "title": title, "app_id": app_id, "pid": 1000 + window_id,
            "workspace_id": workspace_id, "is_focused": False, "is_floating": floating, "is_urgent": False,
            "layout": {"pos_in_scrolling_layout": None if floating else [column, row],
                       "tile_size": [960.0, 1080.0], "window_size": [960, 1080],
                       "tile_pos_in_workspace_view": None, "window_offset_in_tile": [0.0, 0.0]},
            "focus_timestamp": None}


def two_outputs(active=3, focus="DP-1"):
    """Two outputs as niri reports them with empty-workspace-above-first, which HDMI-A-1 turns off: (workspaces, windows).

    DP-1 holds eight workspaces, empty at the top and at the bottom with a
    window on each of 2 to 7, and ACTIVE is its active one. HDMI-A-1 holds
    three, a window on 1 and on 2 and the empty one at the bottom, and 1 is
    active. A window on the first workspace of HDMI-A-1 means that niri keeps
    no empty workspace above it there, which is legitimate: since 25.11, niri
    takes the option per output, and HDMI-A-1 turns it off with
    output "HDMI-A-1" { layout { empty-workspace-above-first false; }; }.
    FOCUS names the output whose active workspace has the focus. The
    workspace with the index n has the id 10 + n on DP-1 and 20 + n on
    HDMI-A-1, and its window the id 100 + n or 200 + n.
    """
    workspaces = [niri_workspace(10 + idx, idx, "DP-1", active=idx == active,
                                 focused=focus == "DP-1" and idx == active) for idx in range(1, 9)]
    workspaces += [niri_workspace(20 + idx, idx, "HDMI-A-1", active=idx == 1,
                                  focused=focus == "HDMI-A-1" and idx == 1) for idx in range(1, 4)]
    windows = [niri_window(100 + idx, 10 + idx, title=f"window {idx}") for idx in range(2, 8)]
    windows += [niri_window(200 + idx, 20 + idx, title=f"window {idx}") for idx in range(1, 3)]
    return workspaces, windows


def by_id(entries, entry_id):
    return next(entry for entry in entries if entry["id"] == entry_id)


def initial_events(workspaces, windows):
    """The two events with which niri's event stream begins, among others."""
    return [{"WorkspacesChanged": {"workspaces": workspaces}}, {"WindowsChanged": {"windows": windows}}]


class NiriStub:
    """A stand-in for niri's socket, which answers the way niri does.

    niri answers the request "EventStream" with {"Ok":"Handled"} and then
    sends one event per line. A check takes the connections of the helper
    one by one and decides what goes back on each.
    """

    def __init__(self, workdir):
        self.path = os.path.join(tempfile.mkdtemp(prefix="n", dir=workdir), "s")
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(16)
        self.server.settimeout(HELPER_TIMEOUT)

    def accept(self):
        """The next connection and the request read from it, or (None, None) if none came in time."""
        try:
            connection, _ = self.server.accept()
        except OSError:
            return None, None
        connection.settimeout(HELPER_TIMEOUT)
        request = b""
        try:
            while not request.endswith(b"\n"):
                chunk = connection.recv(4096)
                if not chunk:
                    break
                request += chunk
        except OSError:
            pass
        return connection, request

    def close(self):
        self.server.close()


def niri_send(connection, *messages):
    """Sends each message as a line of JSON, as niri does; bytes go out as they are."""
    connection.sendall(b"".join((m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n" for m in messages))


class WorkspacesHelper:
    """waybar-niri-workspaces, started as waybar starts a custom module, with a pipe for its output.

    NIRI_SOCKET and WAYBAR_OUTPUT_NAME come from ENV alone, never from the
    session that runs the checks. COMMAND replaces the command line of the
    helper.
    """

    def __init__(self, env, command=None):
        environment = {k: v for k, v in os.environ.items() if k not in ("NIRI_SOCKET", "WAYBAR_OUTPUT_NAME")}
        environment.update(env)
        self.process = subprocess.Popen(command or [repo_path(NIRI_WORKSPACES)], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
        self.pending = b""

    def line(self, timeout=HELPER_TIMEOUT):
        """The next line the helper prints; None once its output has ended, TIMED_OUT if none comes in time."""
        deadline = time.monotonic() + timeout
        fd = self.process.stdout.fileno()
        while b"\n" not in self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                return TIMED_OUT
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                return None
            self.pending += chunk
        line, self.pending = self.pending.split(b"\n", 1)
        return line + b"\n"

    def remaining_lines(self):
        """The lines the helper printed and no check has read yet, once it has ended."""
        return (self.pending + self.process.stdout.read()).splitlines(keepends=True)

    def close_pipe(self):
        """Closes the end of the pipe that waybar reads, as waybar does when it lets go of the module."""
        self.process.stdout.close()

    def ended(self):
        """(exit status, stderr) once the helper has ended, or None if it still runs after HELPER_TIMEOUT."""
        try:
            self.process.wait(HELPER_TIMEOUT)
        except subprocess.TimeoutExpired:
            return None
        return self.process.returncode, self.process.stderr.read()

    def stop(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self.process.stdout.close()
        self.process.stderr.close()


def workspaces_output(label, line, out_errors):
    r"""What waybar makes of LINE, a line the helper printed; None after reporting a missing or broken line.

    Like waybar 0.15, it turns every \x of the line into \u00 before it
    parses the JSON (replaceHexadecimalEscape in include/util/json.hpp).
    """
    if line is TIMED_OUT:
        out_errors.append(f"❌ {label}: printed no line within {HELPER_TIMEOUT} s.")
        return None
    if line is None:
        out_errors.append(f"❌ {label}: ended without printing a line.")
        return None
    line = line.replace(b"\\x", b"\\u00")
    return module_output(label, subprocess.CompletedProcess([], 0, line, b""), out_errors)


def workspaces_show(workdir, label, events, out_errors, output=None):
    """The first line the helper prints once the stand-in for niri has sent EVENTS, parsed; None after a failure.

    OUTPUT goes into WAYBAR_OUTPUT_NAME; None leaves the variable unset.
    """
    stub = NiriStub(workdir)
    env = {"NIRI_SOCKET": stub.path}
    if output is not None:
        env["WAYBAR_OUTPUT_NAME"] = output
    helper = WorkspacesHelper(env)
    try:
        connection, request = stub.accept()
        if connection is None:
            out_errors.append(f"❌ {label}: the helper did not connect to niri within {HELPER_TIMEOUT} s.")
            return None
        with connection:
            if request != b'"EventStream"\n':
                out_errors.append(f"❌ {label}: the helper asked niri for {request!r} instead of the event stream.")
                return None
            niri_send(connection, {"Ok": "Handled"}, *events)
            return workspaces_output(label, helper.line(), out_errors)
    finally:
        helper.stop()
        stub.close()


def workspace_text(text):
    """TEXT without the markup of the highlight that check_workspaces_highlight pins down, or TEXT itself if it has none.

    Every other check that compares the text compares what the highlight
    encloses, so that a change to its markup fails that one check alone. A
    name reaches the text escaped, so every "<" in it starts a tag, and the
    tags go whatever their form; the one space on each side goes as well. A
    highlight around nothing stays as it is: only an empty text hides the
    module.
    """
    plain = re.sub(r"<[^>]*>", "", text)
    inside = plain.removeprefix(" ").removesuffix(" ")
    return inside if plain != text and inside else text


def expect_workspaces(label, out, text, classes, out_errors):
    """The module shows TEXT with CLASSES, once workspace_text has taken the highlight off."""
    if out is None:
        return
    shown = workspace_text(out["text"])
    if shown != text or out["class"] != classes:
        out_errors.append(f"❌ {label}: shows {shown!r} with class {out['class']!r}, "
                          f"expected {text!r} with {classes!r}.")


def check_workspaces_numbers(workdir, out_errors):
    """The text is the index of the active workspace of the bar's output and the index of the last workspace in use there.

    The index is the one that `niri msg action focus-workspace 3` addresses.
    A workspace is in use while it holds a window or carries a name, and the
    active one always counts. niri keeps an empty workspace at the bottom of
    each output, and with empty-workspace-above-first another one at the
    top, which then has the index 1 and so lies within the number. The one
    at the bottom counts only while it is active; otherwise every bar would
    count a workspace that holds nothing. A name follows the numbers after a
    middle dot.
    """
    _, windows = two_outputs()
    named_empty, _ = two_outputs()
    by_id(named_empty, 18)["name"] = "Notes"
    named_empty.append(niri_workspace(19, 9, "DP-1"))
    named_active, _ = two_outputs()
    by_id(named_active, 13)["name"] = "Projekt"
    cases = [
        ("in the typical case", two_outputs(3)[0], "3/7"),
        ("with the empty workspace at the top active", two_outputs(1)[0], "1/7"),
        ("with the empty workspace at the bottom active", two_outputs(8)[0], "8/8"),
        ("with an empty workspace that carries a name", named_empty, "3/8"),
        ("with a name on the active workspace", named_active, "3/7 · Projekt"),
    ]
    for label, workspaces, text in cases:
        label = f"waybar-niri-workspaces {label}"
        out = workspaces_show(workdir, label, initial_events(workspaces, windows), out_errors, output="DP-1")
        expect_workspaces(label, out, text, ["focused"], out_errors)


def check_workspaces_outputs(workdir, out_errors):
    """Each bar shows the output it sits on; without a usable WAYBAR_OUTPUT_NAME, the output that has the focus.

    waybar sets WAYBAR_OUTPUT_NAME for the exec of a custom module. A name
    that matches no workspace, say an output that niri has not yet given
    workspaces to, is treated like a missing one.
    """
    cases = [
        ("on DP-1", "DP-1", "DP-1", "3/7", ["focused"]),
        ("on HDMI-A-1", "HDMI-A-1", "DP-1", "1/2", []),
        ("without WAYBAR_OUTPUT_NAME, DP-1 focused", None, "DP-1", "3/7", ["focused"]),
        ("without WAYBAR_OUTPUT_NAME, HDMI-A-1 focused", None, "HDMI-A-1", "1/2", ["focused"]),
        ("on an output that has no workspaces, HDMI-A-1 focused", "DP-9", "HDMI-A-1", "1/2", ["focused"]),
    ]
    for label, output, focus, text, classes in cases:
        label = f"waybar-niri-workspaces {label}"
        out = workspaces_show(workdir, label, initial_events(*two_outputs(focus=focus)), out_errors, output=output)
        expect_workspaces(label, out, text, classes, out_errors)


def check_workspaces_names(workdir, out_errors):
    """A name is shortened to 24 characters, the last of them an ellipsis, and then escaped for Pango.

    waybar renders the text as Pango markup, where a "<" or "&" from a name
    would break the label or turn into markup. The name is shortened before
    it is escaped, so that the cut neither splits an entity nor counts its
    characters.
    """
    cases = [
        ("Quartalsabschluss Q3 '26", "Quartalsabschluss Q3 '26"),
        ("Quartalsabschluss Q3 '26!", "Quartalsabschluss Q3 '2…"),
        ("Tom & Jerry <Planung> 2026", "Tom &amp; Jerry &lt;Planung&gt; 2…"),
    ]
    for name, shown in cases:
        workspaces, windows = two_outputs()
        by_id(workspaces, 13)["name"] = name
        label = f"waybar-niri-workspaces with the name {name!r}"
        out = workspaces_show(workdir, label, initial_events(workspaces, windows), out_errors, output="DP-1")
        expect_workspaces(label, out, f"3/7 · {shown}", ["focused"], out_errors)


def check_workspaces_highlight(workdir, out_errors):
    """The text stands dark grey in bold on Ditana's orange, with a space inside before and after it; the "?" of a failed connection does not.

    #ffbb00 is the colour of niri's focus ring on the active monitor in the
    skel config.kdl, and the Ditana logo carries it too. The span puts the
    orange behind the text alone, so that it forms a field within the
    module's box, which stays grey and turns red with the class urgent; the
    spaces let the orange enclose the text instead of ending at its first
    and last character. Every bar highlights the active workspace of its own
    output, whether that output has the focus or not, and the name is part
    of the highlighted text. The "?" names no workspace and stays on the
    grey. The other checks compare the text without the markup of the
    highlight, so that a change to its markup fails this check alone. The
    empty text that hides the module outside niri stays empty, which
    check_workspaces_outside_niri pins down: waybar would show a span around
    nothing.
    """
    highlighted = '<span background="#ffbb00" foreground="#262626" weight="bold"> {} </span>'
    _, windows = two_outputs()
    named, _ = two_outputs()
    by_id(named, 13)["name"] = "Tom & Jerry"
    urgent, _ = two_outputs()
    by_id(urgent, 22)["is_urgent"] = True
    cases = [
        ("on the output with the focus", two_outputs()[0], "DP-1", "3/7"),
        ("with a name", named, "DP-1", "3/7 · Tom &amp; Jerry"),
        ("without the focus, with an urgent workspace", urgent, "HDMI-A-1", "1/2"),
    ]
    for label, workspaces, output, text in cases:
        label = f"waybar-niri-workspaces highlighting the active workspace {label}"
        out = workspaces_show(workdir, label, initial_events(workspaces, windows), out_errors, output=output)
        expected = highlighted.format(text)
        if out is not None and out["text"] != expected:
            out_errors.append(f"❌ {label}: shows {out['text']!r}, expected {expected!r}.")

    label = "waybar-niri-workspaces without a connection to niri"
    helper = WorkspacesHelper({"NIRI_SOCKET": os.path.join(workdir, "no-niri-here"), "WAYBAR_OUTPUT_NAME": "DP-1"})
    try:
        out = workspaces_output(label, helper.line(), out_errors)
        if out is not None and out["text"] != "?":
            out_errors.append(f"❌ {label}: shows {out['text']!r}, expected a \"?\" without the highlight.")
    finally:
        helper.stop()


def check_workspaces_backslashes(workdir, out_errors):
    r"""A backslash in a name or a window title reaches the bar as it is, also with an x after it.

    waybar 0.15 turns every \x of a line into \u00 before it parses the JSON,
    which made the title C:\xampp\htdocs show as C:\u00ampp\htdocs and the
    name \x41 as \u0041. workspaces_output does the same as waybar, so the
    check sees what the bar shows.
    """
    workspaces, windows = two_outputs()
    by_id(workspaces, 13)["name"] = "\\x41 \\\\x"
    by_id(windows, 103)["title"] = "C:\\xampp\\htdocs"
    label = "waybar-niri-workspaces with backslashes in a name and a window title"
    out = workspaces_show(workdir, label, initial_events(workspaces, windows), out_errors, output="DP-1")
    expect_workspaces(label, out, "3/7 · \\x41 \\\\x", ["focused"], out_errors)
    if out is not None and "C:\\xampp\\htdocs" not in out["tooltip"]:
        out_errors.append(f"❌ {label}: the tooltip does not show the title 'C:\\xampp\\htdocs': {out['tooltip']!r}.")


def check_workspaces_tooltip(workdir, out_errors):
    """The tooltip lists, for every output, the workspaces that hold windows or carry a name and the active one, with their windows.

    The bar's own output comes first. Each workspace shows its index and
    name, and the active one of each output is marked. Below a workspace
    come its windows in niri's column order, within a column from top to
    bottom, and floating windows last, whatever the order in which niri
    lists them. Each window shows its app ID, of a reverse DNS ID such as
    org.gnome.Nautilus only the last part, shortened to 16 characters, and
    its title shortened to 60. The ID of a Chrome web app contains dots
    without being a reverse DNS ID and stays whole. <tt> keeps the columns
    aligned, and everything from niri is escaped. The bar sits on HDMI-A-1
    here, which sorts after the other two outputs.
    """
    workspaces = [
        niri_workspace(11, 1, "DP-1", active=True, focused=True),
        niri_workspace(12, 2, "DP-1"),
        niri_workspace(21, 1, "HDMI-A-1"),
        niri_workspace(22, 2, "HDMI-A-1", active=True),
        niri_workspace(23, 3, "HDMI-A-1", name="Später"),
        niri_workspace(24, 4, "HDMI-A-1"),
        niri_workspace(31, 1, "DP-2", name="Mail & <Chat>", active=True),
        niri_workspace(32, 2, "DP-2"),
    ]
    long_title = "A window title that goes on and on, long past the width of any tooltip"
    windows = [
        niri_window(224, 22, "com.example.AVeryLongApplicationName", long_title, floating=True),
        niri_window(221, 22, "org.gnome.Nautilus", "Home", column=2, row=1),
        niri_window(225, 22, "chrome-web.whatsapp.com__-Default", "WhatsApp", column=3),
        niri_window(222, 22, "kitty", "~/src & <tests>", column=1),
        niri_window(223, 22, "org.gnome.Nautilus", "Downloads", column=2, row=2),
        niri_window(311, 31, "thunderbird", "Inbox"),
    ]
    expected = "\n".join([
        "<tt>HDMI-A-1",
        "▸ 2",
        f"    {'kitty':16}  ~/src &amp; &lt;tests&gt;",
        f"    {'Nautilus':16}  Home",
        f"    {'Nautilus':16}  Downloads",
        f"    {'chrome-web.what…':16}  WhatsApp",
        f"    {'AVeryLongApplic…':16}  {long_title[:59]}…",
        "  3 · Später",
        "",
        "DP-1",
        "▸ 1",
        "",
        "DP-2",
        "▸ 1 · Mail &amp; &lt;Chat&gt;",
        f"    {'thunderbird':16}  Inbox</tt>",
    ])
    label = "waybar-niri-workspaces tooltip"
    out = workspaces_show(workdir, label, initial_events(workspaces, windows), out_errors, output="HDMI-A-1")
    expect_workspaces(label, out, "2/3", [], out_errors)
    if out is not None and out["tooltip"] != expected:
        out_errors.append(f"❌ {label}:\n{out['tooltip']}\nexpected:\n{expected}")


def check_workspaces_classes(workdir, out_errors):
    """The class "focused" marks the bar whose output has the focus, "urgent" one with an urgent workspace on its output.

    An urgent workspace on another output does not concern this bar; the bar
    on that output shows it.
    """
    cases = [
        ("on the output with the focus", "DP-1", None, ["focused"]),
        ("on an output without the focus", "HDMI-A-1", None, []),
        ("with an urgent workspace on its output", "DP-1", 15, ["focused", "urgent"]),
        ("with an urgent workspace on another output", "HDMI-A-1", 15, []),
        ("without the focus, with an urgent workspace on its output", "HDMI-A-1", 22, ["urgent"]),
    ]
    for label, output, urgent, classes in cases:
        workspaces, windows = two_outputs()
        if urgent is not None:
            by_id(workspaces, urgent)["is_urgent"] = True
        label = f"waybar-niri-workspaces {label}"
        out = workspaces_show(workdir, label, initial_events(workspaces, windows), out_errors, output=output)
        expect_workspaces(label, out, "3/7" if output == "DP-1" else "1/2", classes, out_errors)


def check_workspaces_unknown_events(workdir, out_errors):
    """Events the helper does not know are skipped, in the first burst of the stream as well.

    niri-git has been sending TouchpadToggled since October 2026, and no
    released version of niri-ipc knows it, so a module that parses the
    stream with niri-ipc stops there. The stand-in puts that event, one from
    a niri yet to come, an event that is no object and a line that is no
    JSON between the workspaces and the windows.
    """
    workspaces, windows = two_outputs()
    first, last = initial_events(workspaces, windows)
    events = [first, {"TouchpadToggled": {"on": True}}, {"SomethingFromTheFuture": {"detail": [1, 2]}},
              "UnitEvent", [1, 2], b"no JSON at all", last, {"KeyboardLayoutsChanged": {}}]
    label = "waybar-niri-workspaces with unknown events in the first burst"
    expect_workspaces(label, workspaces_show(workdir, label, events, out_errors, output="DP-1"), "3/7", ["focused"],
                      out_errors)


def check_workspaces_waits_for_windows(workdir, out_errors):
    """Nothing is printed before niri has sent the list of windows.

    The total depends on the workspaces that hold windows: without them the
    typical case would show 3/3 instead of 3/7. A window that opens before
    the list arrives does not make the list known.
    """
    workspaces, windows = two_outputs()
    label = "waybar-niri-workspaces before the windows are known"
    stub = NiriStub(workdir)
    helper = WorkspacesHelper({"NIRI_SOCKET": stub.path, "WAYBAR_OUTPUT_NAME": "DP-1"})
    try:
        connection, _ = stub.accept()
        if connection is None:
            out_errors.append(f"❌ {label}: the helper did not connect to niri within {HELPER_TIMEOUT} s.")
            return
        with connection:
            first, last = initial_events(workspaces, windows)
            niri_send(connection, {"Ok": "Handled"}, first, {"WindowOpenedOrChanged": {"window": windows[0]}})
            early = helper.line(QUIET_PERIOD)
            if early is not TIMED_OUT:
                out_errors.append(f"❌ {label}: printed {early!r}.")
                return
            niri_send(connection, last)
            label = "waybar-niri-workspaces once the windows are known"
            expect_workspaces(label, workspaces_output(label, helper.line(), out_errors), "3/7", ["focused"],
                              out_errors)
    finally:
        helper.stop()
        stub.close()


def check_workspaces_events(workdir, out_errors):
    """Later events change single entries as niri-ipc's EventStreamState does, and only a change prints a line.

    WorkspaceActivated makes a workspace the active one of its output and,
    with "focused", the focused one of all outputs; windows that open and
    close change the workspaces in use; WorkspacesChanged and WindowsChanged
    replace the whole lists. A window that moves to another column sends
    WindowLayoutsChanged alone, and the tooltip follows it.
    WorkspaceActivated and WorkspaceUrgencyChanged naming a workspace that
    is not known change nothing, and neither do WindowClosed and
    WindowLayoutsChanged naming a window that is not known, where
    EventStreamState would panic on WorkspaceActivated, WindowClosed and
    WindowLayoutsChanged. Along with them, the check sends
    WorkspaceActiveWindowChanged naming a workspace that is not known, where
    EventStreamState would panic as well, and WindowUrgencyChanged naming a
    window that is not known; the module shows neither active_window_id nor
    the urgency of a window, so check_workspaces_state_unknown_ids follows
    these two in the helper's State. A step whose events leave the line as
    it is must not print it again, so the last event of each step is the
    one that changes the line; a line printed in between would arrive in
    place of the expected one.
    """
    workspaces, windows = two_outputs()
    replaced, _ = two_outputs(active=5)
    by_id(replaced, 15)["name"] = "Neu"
    moved = niri_window(103, 13, title="window 3", column=3)["layout"]
    steps = [
        ([{"WorkspaceActivated": {"id": 15, "focused": True}}], "5/7", ["focused"], None),
        ([{"WindowFocusChanged": {"id": 105}},
          {"WorkspaceActivated": {"id": 99, "focused": True}},
          {"WorkspaceUrgencyChanged": {"id": 99, "urgent": True}},
          {"WorkspaceActiveWindowChanged": {"workspace_id": 99, "active_window_id": 105}},
          {"WindowClosed": {"id": 999}},
          {"WindowUrgencyChanged": {"id": 999, "urgent": True}},
          {"WindowLayoutsChanged": {"changes": [[999, moved]]}},
          {"WindowOpenedOrChanged": {"window": niri_window(108, 18, title="window 8")}}], "5/8", ["focused"], None),
        ([{"WorkspaceActivated": {"id": 21, "focused": True}}], "5/8", [], None),
        ([{"WindowClosed": {"id": 108}}], "5/7", [], None),
        ([{"WorkspaceUrgencyChanged": {"id": 12, "urgent": True}}], "5/7", ["urgent"], None),
        ([{"WindowOpenedOrChanged": {"window": niri_window(109, 13, title="window 9", column=2)}}],
         "5/7", ["urgent"], ("window 3", "window 9")),
        ([{"WindowLayoutsChanged": {"changes": [[103, moved]]}}], "5/7", ["urgent"], ("window 9", "window 3")),
        ([{"WorkspacesChanged": {"workspaces": replaced}}], "5/7 · Neu", ["focused"], None),
        ([{"WindowsChanged": {"windows": []}}], "5/5 · Neu", ["focused"], None),
    ]
    stub = NiriStub(workdir)
    helper = WorkspacesHelper({"NIRI_SOCKET": stub.path, "WAYBAR_OUTPUT_NAME": "DP-1"})
    try:
        connection, _ = stub.accept()
        if connection is None:
            out_errors.append(f"❌ waybar-niri-workspaces did not connect to niri within {HELPER_TIMEOUT} s.")
            return
        with connection:
            niri_send(connection, {"Ok": "Handled"}, *initial_events(workspaces, windows))
            label = "waybar-niri-workspaces at the start of the event stream"
            out = workspaces_output(label, helper.line(), out_errors)
            expect_workspaces(label, out, "3/7", ["focused"], out_errors)
            for events, text, classes, order in steps:
                niri_send(connection, *events)
                label = f"waybar-niri-workspaces after {', '.join(next(iter(e)) for e in events)}"
                out = workspaces_output(label, helper.line(), out_errors)
                if out is None:
                    return
                expect_workspaces(label, out, text, classes, out_errors)
                if order and not 0 <= out["tooltip"].find(order[0]) < out["tooltip"].find(order[1]):
                    out_errors.append(f"❌ {label}: the tooltip does not list {order[0]!r} before {order[1]!r}: "
                                      f"{out['tooltip']!r}.")
            extra = helper.line(QUIET_PERIOD)
            if extra is not TIMED_OUT:
                out_errors.append(f"❌ waybar-niri-workspaces printed {extra!r} without a change.")
    finally:
        helper.stop()
        stub.close()


# Loads the helper as a module, applies the events received via stdin as a JSON
# list against its State, and prints the workspaces and windows of the State as
# a JSON line immediately after each event.
STATE_PROBE = r'''
import importlib.machinery, importlib.util, json, sys
loader = importlib.machinery.SourceFileLoader("waybar_niri_workspaces", sys.argv[1])
helper = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(helper)
state = helper.State()
for event in json.load(sys.stdin):
    state.apply(event)
    print(json.dumps({"workspaces": state.workspaces, "windows": state.windows}))
'''


def state_after_each(label, events, out_errors):
    """The helper's State after each of EVENTS, as STATE_PROBE prints it; None after reporting a failure.

    JSON turns the ids that key the workspaces and the windows into strings.
    """
    try:
        res = subprocess.run([sys.executable, "-I", "-B", "-c", STATE_PROBE, repo_path(NIRI_WORKSPACES)],
                             input=json.dumps(events), capture_output=True, text=True, timeout=HELPER_TIMEOUT)
    except subprocess.TimeoutExpired:
        out_errors.append(f"❌ {label}: did not finish within {HELPER_TIMEOUT} s.")
        return None
    lines = res.stdout.splitlines()
    try:
        states = [json.loads(line) for line in lines]
    except ValueError:
        states = None
    if res.returncode != 0 or states is None or len(states) != len(events):
        out_errors.append(f"❌ {label}: exit status {res.returncode}, stderr {res.stderr!r}, {len(lines)} lines "
                          f"printed; expected status 0 and a line of JSON for each of the {len(events)} events.")
        return None
    return states


def check_workspaces_window_focus(out_errors):
    """WindowFocusChanged gives the focus to the window it names, and to none without an id; an id that is not known changes nothing.

    niri sends no id once no window has the focus. For an id it does not
    know, EventStreamState takes the focus from every window as well, while
    WindowClosed, WindowUrgencyChanged and WindowLayoutsChanged naming a
    window that is not known change nothing here. The focus of a window does
    not show in the module, so the check applies the events to the helper's
    State and reads the focus from there.
    """
    workspaces, windows = two_outputs()
    by_id(windows, 103)["is_focused"] = True
    steps = [
        ({"WindowFocusChanged": {"id": 105}}, [105]),
        ({"WindowFocusChanged": {"id": 999}}, [105]),
        ({"WindowFocusChanged": {"id": None}}, []),
        ({"WindowFocusChanged": {"id": 999}}, []),
        ({"WindowFocusChanged": {"id": 202}}, [202]),
    ]
    events = initial_events(workspaces, windows) + [event for event, _ in steps]
    expected = [[], [103]] + [focused for _, focused in steps]
    label = "waybar-niri-workspaces following WindowFocusChanged"
    states = state_after_each(label, events, out_errors)
    if states is None:
        return
    got = [sorted(w["id"] for w in (state["windows"] or {}).values() if w.get("is_focused")) for state in states]
    if got != expected:
        out_errors.append(f"❌ {label}: the focused windows went {got!r}; expected {expected!r}.")


def state_changes(before, after):
    """The entries that differ between two States as STATE_PROBE prints them, named like "workspace 15" or "window 105"."""
    changes = []
    for part, noun in (("workspaces", "workspace"), ("windows", "window")):
        old, new = before[part] or {}, after[part] or {}
        changes += [f"{noun} {key}" for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)]
    return changes


def check_workspaces_state_unknown_ids(out_errors):
    """WorkspaceActiveWindowChanged naming a workspace that is not known and WindowUrgencyChanged naming a window that is not known change nothing.

    The module shows neither active_window_id nor the urgency of a window,
    so check_workspaces_events, which sends both, cannot tell what they do.
    The check applies them to the helper's State, as
    check_workspaces_window_focus does with WindowFocusChanged, and compares
    the State after each event with the one before. Before each of them, an
    event of the same kind names a workspace or a window that is known and
    has to change that one entry: a State that the probe printed without its
    workspaces or its windows would otherwise let the event pass.
    """
    workspaces, windows = two_outputs()
    steps = [
        ({"WorkspaceActiveWindowChanged": {"workspace_id": 15, "active_window_id": 105}}, ["workspace 15"]),
        ({"WorkspaceActiveWindowChanged": {"workspace_id": 99, "active_window_id": 105}}, []),
        ({"WindowUrgencyChanged": {"id": 105, "urgent": True}}, ["window 105"]),
        ({"WindowUrgencyChanged": {"id": 999, "urgent": True}}, []),
    ]
    events = initial_events(workspaces, windows) + [event for event, _ in steps]
    states = state_after_each("waybar-niri-workspaces applying events to its State", events, out_errors)
    if states is None:
        return
    for (event, expected), before, after in zip(steps, states[1:], states[2:]):
        changed = state_changes(before, after)
        if changed != expected:
            out_errors.append(f"❌ waybar-niri-workspaces following {json.dumps(event)}: changed "
                              f"{changed or 'nothing'} in its State; expected {expected or 'nothing'}.")


# Loads the helper as a module, puts a pause() in its place that logs every
# delay and immediately returns, then executes it. The stand-in ends the
# helper once it has paused as many times as the check asks.
RECORDED_PAUSES = r'''
import importlib.machinery, importlib.util, json, sys
path, log, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
loader = importlib.machinery.SourceFileLoader("waybar_niri_workspaces", path)
helper = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(helper)
pauses = []
def pause(seconds):
    pauses.append(seconds)
    with open(log, "w") as f:
        json.dump(pauses, f)
    if len(pauses) == count:
        sys.exit(0)
helper.pause = pause
sys.exit(helper.main())
'''


def workspaces_pauses(workdir, env, count):
    """Runs the helper with a stand-in for its pause() until it has paused COUNT times.

    Returns the delays it asked for, the lines it printed and its exit
    status, or None if it did not get there within HELPER_TIMEOUT.
    """
    log = os.path.join(tempfile.mkdtemp(dir=workdir), "pauses")
    helper = WorkspacesHelper(env, [sys.executable, "-I", "-B", "-c", RECORDED_PAUSES,
                                    repo_path(NIRI_WORKSPACES), log, str(count)])
    try:
        ended = helper.ended()
        if ended is None:
            return None
        lines = [json.loads(line) for line in helper.remaining_lines()]
        with open(log) as f:
            return {"pauses": json.load(f), "lines": lines, "status": ended[0], "stderr": ended[1]}
    except (OSError, ValueError):
        return None
    finally:
        helper.stop()


def check_workspaces_reconnect(workdir, out_errors):
    """After a connection fails or ends, the helper shows "?" and tries again after 1, 2, 4 and then every 8 seconds.

    A connection that niri answered starts the series again at 1 second; an
    answer that refuses the event stream does not count as one. The helper
    runs with a stand-in for its pause(), which records each delay and
    returns at once, so that the check neither waits 15 seconds nor depends
    on how busy the machine is. The stand-in for niri closes connections
    without an answer, refuses one, and answers one with the workspaces and
    windows before it closes it.
    """
    missing = os.path.join(workdir, "no-niri-here")
    run = workspaces_pauses(workdir, {"NIRI_SOCKET": missing, "WAYBAR_OUTPUT_NAME": "DP-1"}, 5)
    label = "waybar-niri-workspaces without a niri to connect to"
    if run is None or run["pauses"] != [1, 2, 4, 8, 8] or run["status"] != 0 or run["stderr"]:
        out_errors.append(f"❌ {label}: expected the delays [1, 2, 4, 8, 8], got {run!r}.")
    elif [(workspace_text(line["text"]), line["class"]) for line in run["lines"]] != [("?", ["error"])] \
            or missing not in run["lines"][0]["tooltip"]:
        out_errors.append(f"❌ {label}: expected one \"?\" of class error that names {missing} in its tooltip, "
                          f"got {run['lines']!r}.")

    script = ["close", "close", "refuse", "close", "close", "answer", "close"]
    stub = NiriStub(workdir)

    def serve():
        for action in script:
            connection, _ = stub.accept()
            if connection is None:
                return
            with connection:
                if action == "refuse":
                    niri_send(connection, {"Err": "the stand-in refuses"})
                elif action == "answer":
                    niri_send(connection, {"Ok": "Handled"}, *initial_events(*two_outputs()))

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    try:
        run = workspaces_pauses(workdir, {"NIRI_SOCKET": stub.path, "WAYBAR_OUTPUT_NAME": "DP-1"}, len(script))
    finally:
        server.join(HELPER_TIMEOUT)
        stub.close()
    label = "waybar-niri-workspaces reconnecting to niri"
    if run is None or run["pauses"] != [1, 2, 4, 8, 8, 1, 2] or run["status"] != 0 or run["stderr"]:
        out_errors.append(f"❌ {label}: expected the delays [1, 2, 4, 8, 8, 1, 2], got {run!r}.")
        return
    shown = [(workspace_text(line["text"]), line["class"]) for line in run["lines"]]
    error = ("?", ["error"])
    if shown != [error, error, error, ("3/7", ["focused"]), error, error]:
        out_errors.append(f"❌ {label}: showed {shown!r}; expected \"?\" for each failure that differs from the "
                          f"one before, and 3/7 while niri answered.")


def expect_quiet_end(label, helper, out_errors):
    """The helper ends with status 0 and nothing on stderr once waybar has closed the pipe."""
    ended = helper.ended()
    if ended is None:
        out_errors.append(f"❌ {label}: still runs {HELPER_TIMEOUT} s after waybar closed the pipe.")
    elif ended != (0, b""):
        out_errors.append(f"❌ {label}: ended with status {ended[0]} and {ended[1]!r} on stderr after waybar closed "
                          f"the pipe; expected status 0 and nothing on stderr.")


def check_workspaces_outside_niri(workdir, out_errors):
    """Without NIRI_SOCKET, the helper prints an empty text once, which hides the module, and keeps running.

    ditana-config sets up waybar alike for niri and Wayfire, so the module is
    in Wayfire's bar as well. waybar 0.15 does not check exec-if for a custom
    module without an interval, so the helper hides the module itself. Were
    it to end, waybar would start it again after restart-interval, every few
    seconds. It ends quietly once waybar closes the pipe.
    """
    label = "waybar-niri-workspaces without NIRI_SOCKET"
    helper = WorkspacesHelper({})
    try:
        out = workspaces_output(label, helper.line(), out_errors)
        if out is not None and out["text"] != "":
            out_errors.append(f"❌ {label}: shows {out['text']!r}, expected an empty text, which hides the module.")
        extra = helper.line(QUIET_PERIOD)
        if extra is not TIMED_OUT:
            out_errors.append(f"❌ {label}: printed {extra!r} after hiding the module, or ended.")
        helper.close_pipe()
        expect_quiet_end(label, helper, out_errors)
    finally:
        helper.stop()


def check_workspaces_closed_pipe(workdir, out_errors):
    """When waybar closes the pipe, the helper ends quietly with status 0, while it follows niri and while it waits to reconnect.

    A write to a closed pipe fails with BrokenPipeError in Python, and an
    exception left unhandled ends the helper with a traceback on stderr,
    which waybar passes on to its log. While the helper follows niri, the
    stand-in sends a change after the pipe is closed, so that the helper has
    a line to print. While it waits to reconnect, nothing it could print
    would differ from the "?" it shows, so only the closed pipe itself can
    end the wait.
    """
    label = "waybar-niri-workspaces following niri"
    stub = NiriStub(workdir)
    helper = WorkspacesHelper({"NIRI_SOCKET": stub.path, "WAYBAR_OUTPUT_NAME": "DP-1"})
    try:
        connection, _ = stub.accept()
        if connection is None:
            out_errors.append(f"❌ {label}: the helper did not connect to niri within {HELPER_TIMEOUT} s.")
        else:
            with connection:
                niri_send(connection, {"Ok": "Handled"}, *initial_events(*two_outputs()))
                workspaces_output(label, helper.line(), out_errors)
                helper.close_pipe()
                try:
                    niri_send(connection, {"WorkspaceActivated": {"id": 15, "focused": True}})
                except OSError:
                    pass
                expect_quiet_end(label, helper, out_errors)
    finally:
        helper.stop()
        stub.close()

    label = "waybar-niri-workspaces waiting to reconnect"
    helper = WorkspacesHelper({"NIRI_SOCKET": os.path.join(workdir, "no-niri-here"), "WAYBAR_OUTPUT_NAME": "DP-1"})
    try:
        out = workspaces_output(label, helper.line(), out_errors)
        expect_workspaces(label, out, "?", ["error"], out_errors)
        helper.close_pipe()
        expect_quiet_end(label, helper, out_errors)
    finally:
        helper.stop()


# Stand-ins for niri msg and rofi; stand_in_home details their behaviour.
NIRI_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

ASCII_CASE = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
args = sys.argv[1:]
with open(os.environ["STUB_NIRI_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
state = os.environ["STUB_NIRI_STATE"]
with open(state) as f:
    workspaces = json.load(f)
focused = next(w for w in workspaces if w["is_focused"])


def done(changed=False):
    if changed:
        with open(state, "w") as f:
            json.dump(workspaces, f)
    sys.exit(0)


def refuse(message):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(2)


if args == ["msg", "-j", "workspaces"]:
    print(json.dumps(workspaces))
    done()
if args[:2] != ["msg", "action"] or len(args) < 3:
    refuse(f"unexpected arguments {args}")
action, rest = args[2], args[3:]
if action == "set-workspace-name":
    if rest[:1] == ["--"]:
        rest = rest[1:]
    elif rest[:1] and rest[0].startswith("-") and rest[0] != "-":
        refuse(f"unexpected argument '{rest[0]}' found")
    if len(rest) != 1:
        refuse(f"unexpected arguments {rest}")
    taken = any(w["name"] is not None and w["name"].translate(ASCII_CASE) == rest[0].translate(ASCII_CASE)
                for w in workspaces)
    if not taken:
        focused["name"] = rest[0]
    done(not taken)
if action == "unset-workspace-name" and not rest:
    focused["name"] = None
    done(True)
refuse(f"unexpected action {args[2:]}")
'''

ROFI_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

args = sys.argv[1:]
with open(os.environ["STUB_ROFI_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
if "-v" in args or "-version" in args:
    print("Version: 2.0.0")
    sys.exit(0)
if "-h" in args or "-help" in args or "--help" in args:
    print("rofi usage:\n\trofi [-options ...]")
    sys.exit(0)
with open(os.environ["STUB_ROFI_ANSWERS"]) as f:
    answers = json.load(f)
if not answers:
    sys.exit(1)
with open(os.environ["STUB_ROFI_ANSWERS"], "w") as f:
    json.dump(answers[1:], f)
answer = answers[0]
if "focus" in answer:
    with open(os.environ["STUB_NIRI_STATE"]) as f:
        workspaces = json.load(f)
    target = next(w for w in workspaces if w["id"] == answer["focus"])
    previous = next(w for w in workspaces if w["output"] == target["output"] and w["is_active"])
    for w in workspaces:
        if w["output"] == target["output"]:
            w["is_active"] = w is target
        w["is_focused"] = w is target
    if previous is not target and previous["name"] is None and previous["active_window_id"] is None:
        workspaces.remove(previous)
        for w in workspaces:
            if w["output"] == previous["output"] and w["idx"] > previous["idx"]:
                w["idx"] -= 1
    with open(os.environ["STUB_NIRI_STATE"], "w") as f:
        json.dump(workspaces, f)
field = args[args.index("-filter") + 1] if "-filter" in args[:-1] else ""
field = answer.get("type", field)
status = answer.get("exit", 0)
if status == 0 or 10 <= status <= 28:
    print(field)
sys.exit(status)
'''

PASS_THROUGH_LAUNCH = '#!/bin/sh\nexec "$@"\n'


def stand_in_home(workdir, workspaces, answers):
    """A directory with the stand-ins for niri and rofi; returns it and the environment that runs with them.

    The stand-in for niri holds WORKSPACES and logs every call. It names
    and unnames the focused workspace, as niri does. Like niri, it drops a
    name without a word that a workspace already carries, the focused one
    included, comparing ASCII letters regardless of case and every other
    character exactly (Rust's eq_ignore_ascii_case). Like clap, which parses
    the arguments of niri msg, it refuses a name that begins with "-" unless
    "--" came before it.

    The stand-in for rofi logs every call and answers with ANSWERS in turn.
    Each answer is what the user does in the dialog: "type" replaces the
    text in the field, which otherwise holds what -filter put there, and
    "exit" is the exit status, 0 (Enter) unless given. "focus" names the id
    of a workspace that gets the focus while the dialog is open, as when the
    user presses a key that niri has bound to focus-workspace-down; it
    becomes the active workspace of its output as well. If the workspace
    that was active there before is empty and unnamed, the stand-in removes
    it, and the workspaces below it on that output move up by one index, as
    niri does with such a workspace between two others once the switch has
    ended. A workspace counts as empty when it has no active_window_id, as
    niri reports one without windows. Like rofi, it prints the field for
    Enter (0) and for a custom key (10 to 28), and nothing for Escape (1).
    Like rofi, it looks for -v and -help among all words of its command
    line, wherever they stand, and then prints its version or its usage
    instead of opening a dialog. A dialog beyond the answers is left with
    Escape.

    PATH holds nothing but the stand-ins, python3 and sh, so that no check
    can reach the real niri or rofi; NIRI_SOCKET and WAYLAND_DISPLAY are
    not passed on either.
    """
    home = tempfile.mkdtemp(dir=workdir)
    bin_dir = os.path.join(home, "bin")
    os.mkdir(bin_dir)
    for name, source in (("niri", NIRI_STAND_IN), ("rofi", ROFI_STAND_IN)):
        write_file(os.path.join(bin_dir, name), source.replace("PYTHON", sys.executable, 1))
        os.chmod(os.path.join(bin_dir, name), 0o755)
    os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
    os.symlink("/bin/sh", os.path.join(bin_dir, "sh"))
    write_file(os.path.join(home, "launch"), PASS_THROUGH_LAUNCH)
    os.chmod(os.path.join(home, "launch"), 0o755)
    write_file(os.path.join(home, "workspaces.json"), json.dumps(workspaces))
    write_file(os.path.join(home, "answers.json"), json.dumps(answers))
    env = {
        "PATH": bin_dir,
        "HOME": home,
        "STUB_NIRI_STATE": os.path.join(home, "workspaces.json"),
        "STUB_NIRI_LOG": os.path.join(home, "niri.log"),
        "STUB_ROFI_LOG": os.path.join(home, "rofi.log"),
        "STUB_ROFI_ANSWERS": os.path.join(home, "answers.json"),
    }
    return home, env


def stand_in_results(home, res):
    """What happened with the stand-ins in HOME during the run RES: niri's calls and workspaces, rofi's calls."""
    with open(os.path.join(home, "workspaces.json")) as f:
        workspaces = json.load(f)
    return {
        "status": None if res is None else res.returncode,
        "stderr": None if res is None else res.stderr,
        "workspaces": workspaces,
        "niri": [json.loads(line) for line in read_lines(os.path.join(home, "niri.log"))],
        "rofi": [json.loads(line) for line in read_lines(os.path.join(home, "rofi.log"))],
    }


def rename_run(workdir, workspaces, answers):
    """Runs rename-niri-workspace with the stand-ins for niri and rofi; see stand_in_home and stand_in_results."""
    home, env = stand_in_home(workdir, workspaces, answers)
    try:
        res = subprocess.run([repo_path(RENAME_WORKSPACE)], env=env, capture_output=True, text=True,
                             timeout=HELPER_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        res = None
    return stand_in_results(home, res)


def niri_actions(run):
    """The actions sent to niri, without the queries."""
    return [call[2:] for call in run["niri"] if call[:2] == ["msg", "action"]]


def rofi_option(argv, option):
    """The value rofi takes for OPTION from ARGV, or None."""
    return argv[argv.index(option) + 1] if option in argv[:-1] else None


def dialog_scene(name=None, other_name=None):
    """Workspace 3 on DP-1 has the focus and carries NAME; workspace 2 on HDMI-A-1 carries OTHER_NAME."""
    return [niri_workspace(12, 2, "DP-1"),
            niri_workspace(13, 3, "DP-1", name=name, active=True, focused=True),
            niri_workspace(21, 1, "HDMI-A-1"),
            niri_workspace(22, 2, "HDMI-A-1", name=other_name, active=True)]


def expect_rename(label, run, names, actions, out_errors):
    """The dialog ended with status 0, sent exactly ACTIONS to niri and left the workspaces with NAMES (id: name)."""
    got = {w["id"]: w["name"] for w in run["workspaces"] if w["id"] in names}
    if run["status"] != 0 or niri_actions(run) != actions or got != names:
        out_errors.append(f"❌ {label}: exit status {run['status']} (stderr {run['stderr']!r}), actions "
                          f"{niri_actions(run)!r}, names {got!r}; expected status 0, actions {actions!r}, "
                          f"names {names!r}.")


def expect_dialogs(label, run, count, out_errors):
    """The dialog opened COUNT times; returns the command lines of rofi, or None after reporting a different count."""
    if len(run["rofi"]) != count:
        out_errors.append(f"❌ {label}: opened rofi {len(run['rofi'])} times, expected {count}: {run['rofi']!r}.")
        return None
    return run["rofi"]


def check_rename_field(workdir, out_errors):
    """The field holds the current name; confirming it unchanged sends nothing to niri.

    The prompt names the workspace by the index that focus-workspace takes,
    and the note below the field says what an empty field does. An unnamed
    workspace starts with an empty field, and confirming that leaves it
    unnamed, again without a call.
    """
    for name in ("Projekt", None):
        label = f"rename-niri-workspace on a workspace named {name!r}, confirmed as it is"
        run = rename_run(workdir, dialog_scene(name), [{}])
        dialogs = expect_dialogs(label, run, 1, out_errors)
        if dialogs and (rofi_option(dialogs[0], "-p") != "Workspace 3" or rofi_option(dialogs[0], "-filter") != name
                        or rofi_option(dialogs[0], "-mesg") != RENAME_HINT):
            out_errors.append(f"❌ {label}: rofi ran with {dialogs[0]!r}; expected the prompt 'Workspace 3', "
                              f"the field holding {name!r} and the note {RENAME_HINT!r}.")
        expect_rename(label, run, {13: name}, [], out_errors)


def check_rename_option_like_names(workdir, out_errors):
    """A name that begins with "-" stays out of rofi's field, and "--" goes before every name sent to niri.

    rofi takes every word of its command line for an option: "-filter -v"
    makes it print its version and exit with 0, and that version would have
    become the name. niri msg parses its arguments with clap, which takes
    "-x" for an option unless "--" came before it.
    """
    label = "rename-niri-workspace on a workspace named '-v'"
    run = rename_run(workdir, dialog_scene("-v"), [{"type": "Neu"}])
    dialogs = expect_dialogs(label, run, 1, out_errors)
    if dialogs and ("-filter" in dialogs[0] or "-v" in dialogs[0]):
        out_errors.append(f"❌ {label}: rofi ran with {dialogs[0]!r}, which puts '-v' on its command line.")
    expect_rename(label, run, {13: "Neu"}, [["set-workspace-name", "--", "Neu"]], out_errors)

    label = "rename-niri-workspace setting the name '-x'"
    run = rename_run(workdir, dialog_scene("Projekt"), [{"type": "-x"}])
    expect_rename(label, run, {13: "-x"}, [["set-workspace-name", "--", "-x"]], out_errors)


def check_rename_empty_field(workdir, out_errors):
    """An empty field removes the name only when the dialog opened with a text in the field, which the user deleted.

    That text is the current name or, when the dialog opens again after a
    conflict, the text entered before. A text that begins with "-" cannot go
    into the field, which then opens empty: confirming it changes nothing,
    and the note says that an empty field keeps the name. Before, Enter on
    that empty field removed the name: with "Projekt" on workspace 3 and
    "-X" on another one, typing "-x" opened the dialog again without a text,
    and Enter took "Projekt" away.
    """
    label = "rename-niri-workspace with the name deleted from the field"
    run = rename_run(workdir, dialog_scene("Projekt"), [{"type": ""}])
    expect_rename(label, run, {13: None}, [["unset-workspace-name"]], out_errors)

    label = "rename-niri-workspace with the text entered before deleted from the field"
    run = rename_run(workdir, dialog_scene("Projekt", "Mail"), [{"type": "mail"}, {"type": ""}])
    dialogs = expect_dialogs(label, run, 2, out_errors)
    if dialogs and rofi_option(dialogs[1], "-filter") != "mail":
        out_errors.append(f"❌ {label}: rofi ran again with {dialogs[1]!r}; expected the field holding 'mail'.")
    expect_rename(label, run, {13: None, 22: "Mail"}, [["unset-workspace-name"]], out_errors)

    label = "rename-niri-workspace with an empty field on a workspace named '-v'"
    run = rename_run(workdir, dialog_scene("-v"), [{}])
    dialogs = expect_dialogs(label, run, 1, out_errors)
    if dialogs and rofi_option(dialogs[0], "-mesg") != RENAME_KEEP_HINT:
        out_errors.append(f"❌ {label}: rofi ran with {dialogs[0]!r}; expected the note {RENAME_KEEP_HINT!r}.")
    expect_rename(label, run, {13: "-v"}, [], out_errors)

    label = "rename-niri-workspace with an empty field after '-x', which workspace 2 on HDMI-A-1 carries as '-X'"
    run = rename_run(workdir, dialog_scene("Projekt", "-X"), [{"type": "-x"}, {}])
    note = f'Workspace 2 on HDMI-A-1 is already named "-X".\n{RENAME_KEEP_HINT}'
    dialogs = expect_dialogs(label, run, 2, out_errors)
    if dialogs and ("-filter" in dialogs[1] or rofi_option(dialogs[1], "-mesg") != note):
        out_errors.append(f"❌ {label}: rofi ran again with {dialogs[1]!r}; expected the field empty and the note "
                          f"{note!r}.")
    expect_rename(label, run, {13: "Projekt", 22: "-X"}, [], out_errors)


def check_rename_cancel(workdir, out_errors):
    """Escape and rofi's custom keys change nothing.

    rofi exits with 1 for Escape and with 10 to 28 for the custom keys
    kb-custom-1 to kb-custom-19; for a custom key it prints the text in the
    field as for Enter.
    """
    for status in (1, 10, 28):
        label = f"rename-niri-workspace left with exit status {status} of rofi"
        run = rename_run(workdir, dialog_scene("Projekt"), [{"type": "Neu", "exit": status}])
        expect_rename(label, run, {13: "Projekt"}, [], out_errors)


def check_rename_case_change(workdir, out_errors):
    """A change of case alone removes the name and then sets it again.

    niri drops a name without a word when a workspace carries it already,
    the focused one included, and compares ASCII letters regardless of case:
    set-workspace-name alone would leave "projekt" as it was. "Ä" and "ä"
    are no ASCII letters and differ for niri, so that change is a plain
    rename.
    """
    label = "rename-niri-workspace changing 'projekt' to 'Projekt'"
    run = rename_run(workdir, dialog_scene("projekt"), [{"type": "Projekt"}])
    expect_rename(label, run, {13: "Projekt"},
                  [["unset-workspace-name"], ["set-workspace-name", "--", "Projekt"]], out_errors)

    label = "rename-niri-workspace changing 'äpfel' to 'Äpfel'"
    run = rename_run(workdir, dialog_scene("äpfel"), [{"type": "Äpfel"}])
    expect_rename(label, run, {13: "Äpfel"}, [["set-workspace-name", "--", "Äpfel"]], out_errors)


def check_rename_taken_name(workdir, out_errors):
    """A name another workspace carries opens the dialog again, with the text as entered and a note naming that workspace and its output.

    niri would drop the name without a word. The comparison is niri's, so
    "MAIL & <CHAT>" is taken by "Mail & <Chat>" while "äpfel" is not taken
    by "Äpfel". The note is Pango markup, and the name in it escaped. The
    text entered again follows the rule for the field: one that begins with
    "-" stays out of it.
    """
    label = "rename-niri-workspace with a name that workspace 2 on HDMI-A-1 carries"
    run = rename_run(workdir, dialog_scene(None, "Mail & <Chat>"), [{"type": "MAIL & <CHAT>"}, {"type": "Post"}])
    note = f'Workspace 2 on HDMI-A-1 is already named "Mail &amp; &lt;Chat&gt;".\n{RENAME_HINT}'
    dialogs = expect_dialogs(label, run, 2, out_errors)
    if dialogs and (rofi_option(dialogs[1], "-filter") != "MAIL & <CHAT>" or rofi_option(dialogs[1], "-mesg") != note
                    or rofi_option(dialogs[1], "-p") != "Workspace 3"):
        out_errors.append(f"❌ {label}: rofi ran again with {dialogs[1]!r}; expected the field holding "
                          f"'MAIL & <CHAT>' and the note {note!r}.")
    expect_rename(label, run, {13: "Post", 22: "Mail & <Chat>"}, [["set-workspace-name", "--", "Post"]], out_errors)

    label = "rename-niri-workspace with 'äpfel' while workspace 2 on HDMI-A-1 carries 'Äpfel'"
    run = rename_run(workdir, dialog_scene(None, "Äpfel"), [{"type": "äpfel"}])
    expect_dialogs(label, run, 1, out_errors)
    expect_rename(label, run, {13: "äpfel", 22: "Äpfel"}, [["set-workspace-name", "--", "äpfel"]], out_errors)

    label = "rename-niri-workspace with '-x' while workspace 2 on HDMI-A-1 carries '-X'"
    run = rename_run(workdir, dialog_scene(None, "-X"), [{"type": "-x"}, {"exit": 1}])
    dialogs = expect_dialogs(label, run, 2, out_errors)
    if dialogs and ("-filter" in dialogs[1] or '"-X"' not in (rofi_option(dialogs[1], "-mesg") or "")):
        out_errors.append(f"❌ {label}: rofi ran again with {dialogs[1]!r}; expected the field empty and a note "
                          f"naming '-X'.")
    expect_rename(label, run, {13: None, 22: "-X"}, [], out_errors)


def check_rename_focus_moved(workdir, out_errors):
    """When another workspace has the focus by the time the user confirms, the dialog changes nothing.

    niri keeps handling its key bindings while rofi is open, since rofi asks
    for a shortcuts inhibitor only with -global-kb. The dialog reads the
    focused workspace again after the user confirms; without comparing it to
    the one it opened for, Mod+Page_Down pressed during the dialog gave the
    name to the workspace below, and an empty field removed that one's name.
    The stand-in for rofi moves the focus before it answers: from workspace 3
    to workspace 4 below it, as Mod+Page_Down does, in the first dialog and
    in one opened again after a conflict. Such a move changes the index and
    the name of the focused workspace alike, so a dialog that compared
    either of them in place of the id would pass those cases too. Comparing
    the name, it would name the wrong workspace when the focus moves from
    one unnamed workspace to another; comparing the output and the index,
    when niri removes the workspace that the focus left, empty and unnamed,
    and the one below takes its index. Each of these two is a case of its
    own. In the first, workspace 3 holds a window, so that niri keeps it and
    workspace 4 keeps its index; in the second, both workspaces are unnamed
    as well, so that neither the output nor the index nor the name, nor all
    of them together, tell them apart.

    Each case also checks that the focus did move, to the index the case
    gives, and that nothing went to stderr: a case naming a target that its
    scene does not hold makes the stand-in for rofi end with a traceback and
    exit status 1, which the dialog takes for Escape, so the case would pass
    without the dialog comparing anything; and a workspace 4 that kept its
    index, because the stand-in left the empty workspace 3 in place, would
    let a dialog pass that compared the index.
    """
    named = dialog_scene("Projekt", "Mail & <Chat>") + [niri_workspace(14, 4, "DP-1", name="Unten")]
    named_kept = {13: "Projekt", 14: "Unten", 22: "Mail & <Chat>"}
    unnamed = dialog_scene() + [niri_workspace(14, 4, "DP-1")]
    by_id(unnamed, 13)["active_window_id"] = 103
    emptied = dialog_scene() + [niri_workspace(14, 4, "DP-1")]
    cases = [
        ("a new name after the focus moved to workspace 4", named, [{"type": "Neu", "focus": 14}], named_kept, 4),
        ("an empty field after the focus moved to workspace 4", named, [{"type": "", "focus": 14}], named_kept, 4),
        ("a new name in the dialog opened again after the focus moved to workspace 4", named,
         [{"type": "MAIL & <CHAT>"}, {"type": "Neu", "focus": 14}], named_kept, 4),
        ("a new name after the focus moved from the unnamed workspace 3 to the unnamed workspace 4", unnamed,
         [{"type": "Neu", "focus": 14}], {13: None, 14: None}, 4),
        # Workspace 3 is empty and lacks a name, just as it was after the user
        # closed its last window, and niri retains it solely while it remains
        # active. Pressing Mod+Page_Down in the dialog moves the focus to
        # workspace 4, and upon completion of the switch, niri removes workspace
        # 3, causing workspace 4 to assume index 3. DP-1 continues to be the
        # focused output, so rofi, whose layer surface lies there, keeps the
        # keyboard, and the user can confirm. The focused workspace then aligns
        # with the one the dialog initially opened for, matching in output,
        # index and name, and differs only in its id.
        ("a new name after the focus moved from the empty workspace 3 to workspace 4, which then took the index 3",
         emptied, [{"type": "Neu", "focus": 14}], {14: None}, 3),
    ]
    for case, scene, answers, names, index in cases:
        label = f"rename-niri-workspace confirming {case}"
        target = next(answer["focus"] for answer in answers if "focus" in answer)
        run = rename_run(workdir, scene, answers)
        focused = [(w["id"], w["idx"]) for w in run["workspaces"] if w["is_focused"]]
        if focused != [(target, index)] or run["stderr"]:
            out_errors.append(f"❌ {label}: the focus ended on {focused!r} (id, index) with {run['stderr']!r} on "
                              f"stderr; expected it on the id {target} at the index {index}, where the stand-in for "
                              f"rofi moves it, and nothing on stderr.")
            continue
        expect_dialogs(label, run, len(answers), out_errors)
        expect_rename(label, run, names, [], out_errors)


def check_workspaces_commands(bar_config, workdir, out_errors):
    """A click on the module opens the rename dialog for the focused workspace, and the module does not respond to scrolling.

    waybar 0.15 sets WAYBAR_OUTPUT_NAME for exec only: AModule starts the
    commands for clicks and scrolling through forkExec without the output,
    so no command can address the bar's output by name. A click needs none,
    as niri focuses the output under the pointer on every click that hits
    no window, before waybar starts the command. A command that focused the
    output from WAYBAR_OUTPUT_NAME first would send focus-monitor with an
    empty name, which niri ignores.

    Scrolling on the module used to switch the workspaces of the focused
    output. With warp-mouse-to-focus, which the niri config of the skel
    turns on, niri puts the pointer onto the window that has the focus after
    focus-workspace-up and focus-workspace-down, so once a switch reached a
    workspace with a window, the next step of the mouse wheel scrolled in
    that window, a page in the browser for instance. waybar also takes every
    smooth-scroll event of a touchpad for a scroll command of its own, as
    smooth-scrolling-threshold is 0 unless set, so a short swipe skipped
    several workspaces, whereas the skel rate-limits its bindings for the
    mouse wheel with cooldown-ms=150. Mod+mouse wheel and the keyboard
    shortcuts switch workspaces instead. waybar connects no handler for
    scrolling to a custom module that has none of on-scroll-up,
    on-scroll-down, on-scroll-left and on-scroll-right, so the module must
    have none of them.

    The click runs here through /bin/sh without WAYBAR_OUTPUT_NAME, as
    waybar runs it, with a launch that passes its arguments straight on,
    the dialog from this repository and the stand-ins for niri and rofi.
    Workspace 3 on DP-1 has the focus, as niri leaves it after a click on
    the bar of DP-1, so the dialog has to ask for workspace 3, and leaving
    it with Escape has to send niri nothing.
    """
    bars = bar_config if isinstance(bar_config, list) else [bar_config]
    module = next((bar[WORKSPACES_MODULE] for bar in bars if isinstance(bar.get(WORKSPACES_MODULE), dict)), None)
    if module is None:
        out_errors.append(f"❌ waybar has no '{WORKSPACES_MODULE}' module to check the commands of.")
        return
    scroll_keys = sorted(key for key in module if key.startswith("on-scroll"))
    if scroll_keys:
        out_errors.append(f"❌ waybar '{WORKSPACES_MODULE}' responds to scrolling through {', '.join(scroll_keys)}; "
                          f"after a switch, niri puts the pointer onto the window that has the focus, where the next "
                          f"step of the mouse wheel lands.")
    label = f"waybar '{WORKSPACES_MODULE}' on-click"
    command = module.get("on-click")
    if not isinstance(command, str):
        out_errors.append(f"❌ {label} is missing.")
        return
    home, env = stand_in_home(workdir, dialog_scene(), [{"exit": 1}])
    helpers = os.path.abspath(repo_path("/usr/lib/ditana")) + "/"
    command = command.replace(LAUNCH, os.path.join(home, "launch")).replace("/usr/lib/ditana/", helpers)
    try:
        res = subprocess.run(["/bin/sh", "-c", command], env=env, capture_output=True, text=True,
                             timeout=HELPER_TIMEOUT)
    except subprocess.TimeoutExpired:
        res = None
    run = stand_in_results(home, res)
    if run["status"] != 0 or niri_actions(run):
        out_errors.append(f"❌ {label}: exit status {run['status']} (stderr {run['stderr']!r}), sent "
                          f"{niri_actions(run)!r} to niri; expected status 0 and nothing sent.")
    opened = [rofi_option(argv, "-p") for argv in run["rofi"]]
    if opened != ["Workspace 3"]:
        out_errors.append(f"❌ {label}: opened the dialogs {opened!r}; expected ['Workspace 3'].")


def check_niri_workspaces(all_settings, out_errors):
    with tempfile.TemporaryDirectory() as workdir:
        check_workspaces_numbers(workdir, out_errors)
        check_workspaces_outputs(workdir, out_errors)
        check_workspaces_names(workdir, out_errors)
        check_workspaces_highlight(workdir, out_errors)
        check_workspaces_backslashes(workdir, out_errors)
        check_workspaces_tooltip(workdir, out_errors)
        check_workspaces_classes(workdir, out_errors)
        check_workspaces_unknown_events(workdir, out_errors)
        check_workspaces_waits_for_windows(workdir, out_errors)
        check_workspaces_events(workdir, out_errors)
        check_workspaces_window_focus(out_errors)
        check_workspaces_state_unknown_ids(out_errors)
        check_workspaces_reconnect(workdir, out_errors)
        check_workspaces_outside_niri(workdir, out_errors)
        check_workspaces_closed_pipe(workdir, out_errors)
        check_rename_field(workdir, out_errors)
        check_rename_option_like_names(workdir, out_errors)
        check_rename_empty_field(workdir, out_errors)
        check_rename_cancel(workdir, out_errors)
        check_rename_case_change(workdir, out_errors)
        check_rename_taken_name(workdir, out_errors)
        check_rename_focus_moved(workdir, out_errors)
        try:
            bar_config = installed_waybar_config(all_settings, workdir)
        except (RuntimeError, ValueError):
            bar_config = None
        if bar_config is not None:
            check_workspaces_commands(bar_config, workdir, out_errors)


print("🔍 Checking the waybar module for niri's workspaces and its rename dialog...")
niri_errors = []
check_niri_workspaces(settings, niri_errors)
for line in niri_errors:
    print(line)
if niri_errors:
    errors = True

# ---------------------------------------------------------------------------
# waybar-display-scale adjusts the bar's dimensions according to the largest
# display's DPI and pixel width.
#
# Every check runs the script on copies of the skel waybar files, with its
# own display-info and only stubs and the utilities the script requires on
# its PATH, ensuring that no check has the ability to restart the waybar on
# the machine where it is being run.
# ---------------------------------------------------------------------------

DISPLAY_SCALE_STUBS = {
    "systemctl": '#!/bin/sh\nprintf "systemctl %s\\n" "$*" >> "$STUB_LOG"\n'
                 'case "$*" in *is-active*) exit 3 ;; esac\n',
    "pgrep": '#!/bin/sh\nprintf "pgrep %s\\n" "$*" >> "$STUB_LOG"\n'
             '[ -n "$STUB_WAYBAR_RUNNING" ] && [ ! -e "$STUB_LOG.killed" ] || exit 1\n'
             'echo "$STUB_WAYBAR_RUNNING"\n',
    "pkill": '#!/bin/sh\nprintf "pkill %s\\n" "$*" >> "$STUB_LOG"\n'
             '[ -n "$STUB_WAYBAR_RUNNING" ] || exit 1\n: > "$STUB_LOG.killed"\n',
    "uwsm": '#!/bin/sh\nprintf "uwsm %s\\n" "$*" >> "$STUB_LOG"\nexit 1\n',
    "inotifywait": '#!/bin/sh\nprintf "inotifywait %s\\n" "$*" >> "$STUB_LOG"\n',
}
DISPLAY_SCALE_LAUNCH_STUB = '#!/bin/sh\nprintf "launch %s\\n" "$*" >> "$STUB_LOG"\n'
DISPLAY_SCALE_TOOLS = ("awk", "sed", "mktemp", "cmp", "cat", "rm", "dirname", "basename", "sleep", "grep", "head")
DISPLAY_SCALE_TIMEOUT = 10
DISPLAY_INFO_DIRECTORY = object()


def display_scale_home(workdir, display_info, style=None, niri=True):
    """Prepares one run of waybar-display-scale below WORKDIR and returns its directory.

    The directory holds config/waybar with a copy of the skel config.jsonc, of
    the skel niri.jsonc if NIRI is set, and of the skel style.css (or STYLE in
    its place), a display-info file holding DISPLAY_INFO (no file if it is
    None, a directory if it is DISPLAY_INFO_DIRECTORY), bin with the stubs and
    links to the tools the script needs, and the stub of launch, which is not
    in bin.
    """
    root = tempfile.mkdtemp(dir=workdir)
    waybar = os.path.join(root, "config", "waybar")
    os.makedirs(waybar)
    shutil.copy(repo_path(WAYBAR_CONFIG), waybar)
    if niri:
        shutil.copy(repo_path(WAYBAR_NIRI_CONFIG), waybar)
    if style is None:
        shutil.copy(repo_path(WAYBAR_STYLE), waybar)
    else:
        write_file(os.path.join(waybar, "style.css"), style)
    if display_info is DISPLAY_INFO_DIRECTORY:
        os.mkdir(os.path.join(root, "display-info"))
    elif display_info is not None:
        write_file(os.path.join(root, "display-info"), display_info)
    for name in ("home", "tmp", "bin"):
        os.mkdir(os.path.join(root, name))
    for name, body in DISPLAY_SCALE_STUBS.items():
        write_file(os.path.join(root, "bin", name), body)
        os.chmod(os.path.join(root, "bin", name), 0o755)
    write_file(os.path.join(root, "launch"), DISPLAY_SCALE_LAUNCH_STUB)
    os.chmod(os.path.join(root, "launch"), 0o755)
    for tool in DISPLAY_SCALE_TOOLS:
        os.symlink(shutil.which(tool), os.path.join(root, "bin", tool))
    return root


def display_scale_run(root, args=("--once",), waybar_running=None):
    """Runs waybar-display-scale on the files below ROOT.

    The environment is built from scratch: PATH holds the stubs and the tools
    only; HOME, XDG_CONFIG_HOME and TMPDIR lie below ROOT, and so do
    DITANA_DISPLAY_INFO and DITANA_LAUNCH_BIN, whose stub is not on PATH;
    neither XDG_RUNTIME_DIR nor a D-Bus address is passed on. systemctl finds
    no active unit and pgrep no waybar, so a restart attempt ends after these
    questions and never reaches pkill, uwsm or launch. WAYBAR_RUNNING is the
    pid of a process that stands in for a waybar started by hand or by niri:
    pgrep then finds it until the pkill stub has been called, uwsm reports no
    session, and the restart goes on to launch.
    Even the real launch could start nothing here: it is a
    "#!/usr/bin/env bash" script, and bash is not on this PATH. The
    inotifywait stub watches nothing and ends at once, which ends the loop
    of a run without --once.

    Returns the exit status, stdout, stderr and the calls the stubs recorded
    during this run, one "name arguments" line each, or None if the run did
    not finish within DISPLAY_SCALE_TIMEOUT seconds.
    """
    calls = os.path.join(root, "calls")
    for path in (calls, calls + ".killed"):
        if os.path.exists(path):
            os.remove(path)
    env = {
        "PATH": os.path.join(root, "bin"),
        "HOME": os.path.join(root, "home"),
        "XDG_CONFIG_HOME": os.path.join(root, "config"),
        "TMPDIR": os.path.join(root, "tmp"),
        "DITANA_DISPLAY_INFO": os.path.join(root, "display-info"),
        "DITANA_LAUNCH_BIN": os.path.join(root, "launch"),
        "STUB_LOG": calls,
    }
    if waybar_running is not None:
        env["STUB_WAYBAR_RUNNING"] = str(waybar_running)
    try:
        res = subprocess.run([repo_path(WAYBAR_DISPLAY_SCALE)] + list(args), env=env,
                             capture_output=True, text=True, timeout=DISPLAY_SCALE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    return {"status": res.returncode, "stdout": res.stdout, "stderr": res.stderr, "calls": read_lines(calls)}


def display_scale_files(root):
    """The content of config.jsonc, style.css and niri.jsonc below ROOT, None for one that is not there."""
    contents = []
    for name in ("config.jsonc", "style.css", "niri.jsonc"):
        path = os.path.join(root, "config", "waybar", name)
        if os.path.exists(path):
            with open(path) as f:
                contents.append(f.read())
        else:
            contents.append(None)
    return tuple(contents)


# The rule of style.css that keeps room for the window buttons under niri.
TASKBAR_ROOM_RE = re.compile(r"^\.modules-center\s+scrolledwindow\s*\{([^}]*)\}", re.M)


def display_scale_sizes(root):
    """The sizes the waybar files below ROOT carry, as far as waybar-display-scale may change them.

    The font size is the one of the first "* {" rule, and the room for the
    window buttons under niri the min-width of the first
    ".modules-center scrolledwindow {" rule, comments left out. The
    min-widths of the other rules are those of the launchers.
    """
    config, style, niri = display_scale_files(root)
    bar = jsonc_loads(config)
    buttons = jsonc_loads(niri).get(WINDOW_BUTTONS, {}) if niri else {}
    css = re.sub(r"/\*.*?\*/", "", style, flags=re.S)
    font = re.search(r"^\*\s*\{[^}]*?font-size:\s*(\d+)px", css, re.M)
    room = TASKBAR_ROOM_RE.search(css)
    return {
        "height": bar.get("height"),
        "taskbar icon-size": bar.get("wlr/taskbar", {}).get("icon-size"),
        "background-size": set(re.findall(r"background-size: (\d+px \d+px)", css)),
        "min-width": set(re.findall(r"min-width: (\d+px)", TASKBAR_ROOM_RE.sub("", css))),
        "font-size of * {": int(font.group(1)) if font else None,
        "icon_size under niri": buttons.get("icon_size"),
        "room for the window buttons under niri": re.findall(r"min-width: (\d+px)", room.group(1)) if room else None,
    }


def expected_display_scale_sizes(height, icon_size, bg_size, min_width, font_size, button_icon, room):
    """The sizes that display_scale_sizes() reads. room is that for four window buttons, each as wide as its icon and 12 px of padding and margin, and the pixel the module takes in addition."""
    return {
        "height": height,
        "taskbar icon-size": icon_size,
        "background-size": {f"{bg_size}px {bg_size}px"},
        "min-width": {f"{min_width}px"},
        "font-size of * {": font_size,
        "icon_size under niri": button_icon,
        "room for the window buttons under niri": [f"{room}px"],
    }


def display_scale_ran(label, run, out_errors):
    """Reports a run that hung or failed; returns whether it ended with status 0."""
    if run is None:
        out_errors.append(f"❌ waybar-display-scale, {label}: did not finish within {DISPLAY_SCALE_TIMEOUT} s.")
        return False
    if run["status"] != 0:
        out_errors.append(f"❌ waybar-display-scale, {label}: exit status {run['status']} "
                          f"(stdout {run['stdout']!r}, stderr {run['stderr']!r}).")
        return False
    return True


def check_display_scale_sizes(workdir, out_errors):
    """The bar is sized for the first display in display-info, by its DPI and by its width.

    The DPI alone used to decide. On a laptop with a 1920x1080 panel at 128 DPI
    that gave a bar 59 px high with an 18 px font, and the launchers and the
    modules on the right filled the whole width: not a single taskbar icon had
    room. A display narrower than 40 bar heights now shrinks height, icons and
    font by the factor it lacks, but not below three quarters. akino, a 5120 px
    wide monitor at 141 DPI, keeps the sizes of the skel files, which were made
    for it; its display-info is taken as it is, with a smaller second display
    that must not count. A 24-inch 1080p monitor is wide enough for its smaller
    bar, and a 1366x768 panel at 100 DPI would need less than three quarters
    and gets the floor. Every size is rounded half up.

    The window buttons in niri.jsonc follow the height of the bar like
    everything else. Left at 48 px, the size for a bar of 64 px, their icons
    would make the bar of the laptop higher than the 48 px it is meant to
    have, since a button needs room for its padding and its border as well.
    The room that style.css keeps for four of them follows their icons; it
    would hold fewer of them, or more, where a font size or the width of a
    launcher set it, since the icons of the buttons grow with the DPI and
    the font does not.
    """
    cases = [
        ("akino", "DP-1 140.68 5120 2160\nHDMI-A-1 105.51 1920 1080\n", (64, 64, 56, 64, 18, 48, 241)),
        ("the Dell laptop", "eDP-1 128.34 1920 1080\n", (48, 48, 42, 48, 15, 36, 193)),
        ("a 24-inch 1080p monitor", "HDMI-A-1 92 1920 1080\n", (44, 44, 39, 44, 18, 33, 181)),
        ("a 1366x768 panel", "eDP-1 100 1366 768\n", (36, 36, 31, 36, 14, 27, 157)),
        ("a laptop 1920x1200 at 162 DPI", "eDP-1 162 1920 1200\n", (54, 54, 48, 54, 14, 41, 213)),
    ]
    for label, display_info, sizes in cases:
        root = display_scale_home(workdir, display_info)
        if not display_scale_ran(f"on {label}", display_scale_run(root), out_errors):
            continue
        got = display_scale_sizes(root)
        for key, want in expected_display_scale_sizes(*sizes).items():
            if got[key] != want:
                out_errors.append(f"❌ waybar-display-scale on {label} ({display_info.splitlines()[0]}) "
                                  f"set {key} to {got[key]!r}, expected {want!r}.")


def check_display_scale_without_niri(workdir, out_errors):
    """Without niri there is no niri.jsonc: the other two files get their sizes, and none is put in its place.

    waybar is installed for Wayfire alone as well, and only install-niri ships
    niri.jsonc.
    """
    root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n", niri=False)
    if not display_scale_ran("without niri.jsonc", display_scale_run(root), out_errors):
        return
    height, niri = display_scale_sizes(root)["height"], display_scale_files(root)[2]
    if height != 48 or niri is not None:
        out_errors.append(f"❌ waybar-display-scale without niri.jsonc: set the height to {height!r}, expected 48, "
                          f"and {'left no niri.jsonc' if niri is None else 'created a niri.jsonc'}.")


def check_display_scale_keeps_button_widths(workdir, out_errors):
    """The widths of the window buttons in niri.jsonc stay as they are; only their icons follow the display.

    niri_window_buttons heeds min_button_width and max_button_width only
    with titles shown. The script used to set both to the size of a launcher
    icon, which changed nothing without titles, and took the widths of a
    user who showed the titles, and with them the titles, at the next login
    or change of display.
    """
    root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n")
    path = os.path.join(root, "config", "waybar", "niri.jsonc")
    with open(path) as f:
        skel = f.read()
    shown = skel.replace('"show_window_titles": false,',
                         '"show_window_titles": true,\n    "min_button_width": 150,\n    "max_button_width": 235,')
    if shown == skel:
        out_errors.append(f"❌ {WAYBAR_NIRI_CONFIG} has no \"show_window_titles\": false, to show the titles in place of.")
        return
    write_file(path, shown)
    if not display_scale_ran("with titles shown", display_scale_run(root), out_errors):
        return
    buttons = jsonc_loads(display_scale_files(root)[2]).get(WINDOW_BUTTONS, {})
    got = {key: buttons.get(key) for key in ("min_button_width", "max_button_width", "icon_size")}
    want = {"min_button_width": 150, "max_button_width": 235, "icon_size": 36}
    if got != want:
        out_errors.append(f"❌ waybar-display-scale with titles shown under niri set {got!r}, expected {want!r}: the "
                          f"widths of the buttons are the user's.")


def check_display_scale_leaves_other_sizes(workdir, out_errors):
    """Only the sizes that follow the display change; every other size stays as it is.

    The tray has an icon-size of its own in config.jsonc, and the launcher
    rules hide their labels with "font-size: 0;". A font size in px that the
    user gave to another rule is theirs. The font size of "* {" is found by
    the braces of the rule, outside of comments, and not by lines. Each case
    after the first is a form that a line-based sed range got wrong: "* {" on
    a single line, where a range would have run on into the next rule; a rule
    of the user on the line of a one-line "* {" without a font size, or on the
    line that closes "* {", where the substitution took the user's font size;
    a block comment in the style of the skel's, whose lines begin with " * ",
    one of them with "{", which opened a range through the user's next rule;
    and a "}" in a comment inside "* {", which ended the range before the font
    size, so that the font kept its size on a narrow display. The last two
    cases put something before "* {": a rule of the user, since "* {" is found
    by its selector and not by being the first rule, and an @import, which
    ends with ";" rather than with a brace, as many waybar themes begin.
    """
    user_rule = "#clock {\n  font-size: 20px;\n}\n"
    one_line_rule = "#clock { font-size: 20px; }"
    with open(repo_path(WAYBAR_STYLE)) as f:
        skel_style = f.read()
    cases = [
        ("the skel style.css with a rule of the user", skel_style + "\n" + user_rule, 15, user_rule),
        ('a one-line "* {" followed by a rule of the user',
         "* { font-family: sans-serif; font-size: 18px; }\n" + user_rule, 15, user_rule),
        ('a rule of the user on the line of a one-line "* {" without a font size',
         "* { font-family: sans-serif; } " + one_line_rule + "\n", None, one_line_rule),
        ('a rule of the user on the line that closes "* {"',
         "* {\n  font-size: 18px;\n} " + one_line_rule + "\n", 15, one_line_rule),
        ('a block comment with a line that begins with "{", before a rule of the user',
         skel_style + "\n/*\n * Own additions. The sizes below are mine, from the opening\n"
         " * { to the closing brace of each rule.\n */\n" + user_rule, 15, user_rule),
        ('a "}" in a comment inside "* {"',
         "* {\n  /* the size below ends at the } of this rule */\n  font-size: 18px;\n}\n" + user_rule,
         15, user_rule),
        ('a rule of the user before "* {"', user_rule + "\n" + skel_style, 15, user_rule),
        ('an @import before "* {"', '@import "colors.css";\n\n' + skel_style, 15, '@import "colors.css";'),
    ]
    for label, style, want_font, user_text in cases:
        root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n", style)
        if not display_scale_ran(label, display_scale_run(root), out_errors):
            continue
        config, patched, _ = display_scale_files(root)
        font = display_scale_sizes(root)["font-size of * {"]
        if font != want_font:
            out_errors.append(f"❌ waybar-display-scale, {label}: font-size of * {{ is {font!r}, expected {want_font!r}.")
        if user_text not in patched:
            out_errors.append(f"❌ waybar-display-scale, {label}: changed the user's rule {user_text!r}.")
        if patched.count("font-size: 0;") != style.count("font-size: 0;"):
            out_errors.append(f"❌ waybar-display-scale, {label}: changed a \"font-size: 0;\" of the launchers.")
        tray = jsonc_loads(config).get("tray", {}).get("icon-size")
        if tray != 32:
            out_errors.append(f"❌ waybar-display-scale, {label}: set the tray's icon-size to {tray!r}, expected 32.")


def check_display_scale_own_font_rule(workdir, out_errors):
    """A later "* {" rule of the user's own keeps its font size; only the first one, the skel's, follows the display.

    The skel opens style.css with "* {", and that font size is the one the
    script owns. A user who wants a font size of their own adds a "* {" rule
    further down, which CSS lets win. If the script rewrote that one as well,
    a user would have no way to keep a font size of their own; the price of
    keeping one is that the bar does not shrink its font on a narrow display.
    """
    own_rule = "* {\n  font-size: 22px;\n}\n"
    with open(repo_path(WAYBAR_STYLE)) as f:
        style = f.read() + "\n" + own_rule
    root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n", style)
    if not display_scale_ran('with a "* {" rule of the user', display_scale_run(root), out_errors):
        return
    font = display_scale_sizes(root)["font-size of * {"]
    if font != 15:
        out_errors.append(f"❌ waybar-display-scale with a \"* {{\" rule of the user: font-size of the skel's "
                          f"* {{ is {font!r}, expected 15.")
    if own_rule not in display_scale_files(root)[1]:
        out_errors.append(f"❌ waybar-display-scale changed the user's own rule {own_rule!r}.")


def check_display_scale_restarts_on_change(workdir, out_errors):
    """waybar is restarted when the files change, and only then.

    waybar reads its config at start only, so a change needs a restart. A
    restart without one would close whatever menu or tooltip is open, on every
    hotplug of a display. The skel files carry akino's sizes, so akino's
    display-info leaves them as they are; the Dell's changes them. With the
    stubs, a restart attempt shows as systemctl being asked for waybar.service.
    """
    attempt = "systemctl --user is-active --quiet waybar.service"
    for label, display_info, restarts in [("akino", "DP-1 140.68 5120 2160\n", False),
                                          ("the Dell laptop", "eDP-1 128.34 1920 1080\n", True)]:
        root = display_scale_home(workdir, display_info)
        before = display_scale_files(root)
        run = display_scale_run(root)
        if not display_scale_ran(f"on {label}", run, out_errors):
            continue
        changed = display_scale_files(root) != before
        if changed != restarts or (attempt in run["calls"]) != restarts:
            out_errors.append(f"❌ waybar-display-scale on {label}: files {'changed' if changed else 'unchanged'}, "
                              f"stub calls {run['calls']!r}; expected the files "
                              f"{'changed and a restart attempt' if restarts else 'unchanged and no restart attempt'}.")


def check_display_scale_respawns_by_launch(workdir, out_errors):
    """A waybar started by hand is killed and started again by the launch that DITANA_LAUNCH_BIN names.

    Without a systemd unit for waybar and without a uwsm session,
    restart_waybar kills waybar and starts it again through launch.
    check_display_scale_respawn looks at restart_waybar on its own; here the
    whole script runs, so that the launch it calls is the one its LAUNCH takes
    from DITANA_LAUNCH_BIN. The stub of launch is not on PATH: a script that
    called launch by name or by its installed path would miss it.
    """
    root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n")
    with waybar_stand_in() as pid:
        run = display_scale_run(root, waybar_running=pid)
    if not display_scale_ran("with a waybar started by hand", run, out_errors):
        return
    launched = " ".join(["launch", "waybar"] + WAYBAR_STAND_IN_ARGS)
    if "pkill -x waybar" not in run["calls"] or run["calls"][-1:] != [launched]:
        out_errors.append(f"❌ waybar-display-scale with a waybar started by hand: stub calls {run['calls']!r}; "
                          f"expected pkill -x waybar and, last, {launched} through DITANA_LAUNCH_BIN.")


def check_display_scale_second_run(workdir, out_errors):
    """A second run on the same display changes nothing and restarts nothing.

    The service runs the script again on every change of display-info, and
    wayland-display-info rewrites the file when any parameter of any display
    changes. Each run has to arrive at the same files, or waybar would be
    restarted every time.
    """
    root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n")
    if not display_scale_ran("first run", display_scale_run(root), out_errors):
        return
    first = display_scale_files(root)
    run = display_scale_run(root)
    if not display_scale_ran("second run", run, out_errors):
        return
    if display_scale_files(root) != first or run["calls"]:
        out_errors.append(f"❌ waybar-display-scale changed the files again in a second run on the same display, "
                          f"or tried to restart waybar (stub calls {run['calls']!r}).")


def check_display_scale_unusable_display_info(workdir, out_errors):
    """A display-info the script cannot use leaves the files alone, and the run still succeeds.

    wayland-display-info writes an empty file when no display reports a
    physical size, and there is no file before it has run once. A file without
    a DPI in its first line can only come from elsewhere, for example one
    written by hand for DITANA_DISPLAY_INFO to try a size; a size computed from
    it would end up in the user's config. DITANA_DISPLAY_INFO naming a
    directory, say the cache directory instead of the file in it, makes the
    read itself fail, just as a file would that disappears between the check
    for it and the read. The variables the read should have filled were then
    unset, and under set -u the script stopped: --once with status 1, the
    service every three seconds, restarted by Restart=always. A first line
    without a usable width is sized by the DPI alone, as before the width
    counted: for the Dell's DPI that is 59/59/52/59 with the font at 18 px, and
    44 px for the icons of the window buttons, with room for four of them in
    225 px.
    """
    untouched = [
        ("no display-info", None),
        ("a directory in place of display-info", DISPLAY_INFO_DIRECTORY),
        ("an empty display-info", ""),
        ("a first line without a DPI", "eDP-1\n"),
        ("a DPI that is no number", "eDP-1 high 1920 1080\n"),
        ("a line of garbage", "garbage\n"),
    ]
    for label, display_info in untouched:
        root = display_scale_home(workdir, display_info)
        before = display_scale_files(root)
        run = display_scale_run(root)
        if not display_scale_ran(f"with {label}", run, out_errors):
            continue
        if display_scale_files(root) != before or run["calls"]:
            out_errors.append(f"❌ waybar-display-scale with {label}: changed the files or tried to restart "
                              f"waybar (stub calls {run['calls']!r}).")

    for label, display_info in [("no width", "eDP-1 128.34\n"),
                                ("a width that is no number", "eDP-1 128.34 wide 1080\n"),
                                ("a width of 0", "eDP-1 128.34 0 1080\n")]:
        root = display_scale_home(workdir, display_info)
        if not display_scale_ran(f"with {label}", display_scale_run(root), out_errors):
            continue
        got = display_scale_sizes(root)
        want = expected_display_scale_sizes(59, 59, 52, 59, 18, 44, 225)
        if got != want:
            out_errors.append(f"❌ waybar-display-scale with {label} ({display_info.strip()}) set {got!r}, "
                              f"expected the sizes by DPI alone {want!r}.")


def check_display_scale_arguments(workdir, out_errors):
    """--once applies the sizes and exits; without arguments the script watches display-info; anything else is refused.

    --once is what a user runs by hand, and what these checks run: it must not
    start inotifywait. Without arguments the script is the service, and it
    watches the directory of display-info, which DITANA_DISPLAY_INFO has to
    move as well. A wrong argument ends with the usage and exit status 2
    before the files are touched.
    """
    display_info = "eDP-1 128.34 1920 1080\n"
    root = display_scale_home(workdir, display_info)
    run = display_scale_run(root)
    if display_scale_ran("--once", run, out_errors) and any(c.startswith("inotifywait ") for c in run["calls"]):
        out_errors.append(f"❌ waybar-display-scale --once started inotifywait: {run['calls']!r}.")

    root = display_scale_home(workdir, display_info)
    run = display_scale_run(root, ())
    if display_scale_ran("without arguments", run, out_errors):
        watches = [c for c in run["calls"] if c.startswith("inotifywait ")]
        if len(watches) != 1 or not watches[0].endswith(" " + root):
            out_errors.append(f"❌ waybar-display-scale without arguments ran {watches!r}; expected one "
                              f"inotifywait on {root}, the directory of DITANA_DISPLAY_INFO.")
        if display_scale_sizes(root) != expected_display_scale_sizes(48, 48, 42, 48, 15, 36, 193):
            out_errors.append(f"❌ waybar-display-scale without arguments did not size the bar for the Dell laptop: "
                              f"{display_scale_sizes(root)!r}.")

    for args in (["--twice"], ["once"], ["--once", "--once"], ["--once", "extra"], [""]):
        root = display_scale_home(workdir, display_info)
        before = display_scale_files(root)
        run = display_scale_run(root, args)
        if (run is None or run["status"] != 2 or run["stdout"] or "usage:" not in run["stderr"]
                or run["calls"] or display_scale_files(root) != before):
            out_errors.append(f"❌ waybar-display-scale {args!r}: expected the usage, exit status 2 and the files "
                              f"untouched, got {run!r}.")


def check_display_scale_once_reports_failure(workdir, out_errors):
    """--once ends with status 1 when it cannot write the sizes, and leaves the files and waybar alone.

    Whoever runs --once, by hand or from a script, learns only from the status
    that nothing was applied. The script writes through mktemp, which fails
    when the temporary directory is full, read-only or gone; a TMPDIR that does
    not exist is the way to get there here.
    """
    root = display_scale_home(workdir, "eDP-1 128.34 1920 1080\n")
    os.rmdir(os.path.join(root, "tmp"))
    before = display_scale_files(root)
    run = display_scale_run(root)
    if run is None or run["status"] != 1 or run["calls"] or display_scale_files(root) != before:
        out_errors.append(f"❌ waybar-display-scale --once without a usable TMPDIR: expected exit status 1, "
                          f"the files untouched and no restart attempt, got {run!r}.")


print("🔍 Checking how waybar-display-scale sizes the bar...")
display_scale_errors = []
missing_tools = [tool for tool in DISPLAY_SCALE_TOOLS if shutil.which(tool) is None]
if missing_tools:
    display_scale_errors.append(f"❌ waybar-display-scale needs {', '.join(missing_tools)}, missing here.")
else:
    with tempfile.TemporaryDirectory() as workdir:
        check_display_scale_sizes(workdir, display_scale_errors)
        check_display_scale_without_niri(workdir, display_scale_errors)
        check_display_scale_keeps_button_widths(workdir, display_scale_errors)
        check_display_scale_leaves_other_sizes(workdir, display_scale_errors)
        check_display_scale_own_font_rule(workdir, display_scale_errors)
        check_display_scale_restarts_on_change(workdir, display_scale_errors)
        check_display_scale_respawns_by_launch(workdir, display_scale_errors)
        check_display_scale_second_run(workdir, display_scale_errors)
        check_display_scale_unusable_display_info(workdir, display_scale_errors)
        check_display_scale_arguments(workdir, display_scale_errors)
        check_display_scale_once_reports_failure(workdir, display_scale_errors)
for line in display_scale_errors:
    print(line)
if display_scale_errors:
    errors = True

print("🔍 Checking Thunar custom actions...")
thunar_errors = []
check_thunar_actions(settings, thunar_errors)
for line in thunar_errors:
    print(line)
if thunar_errors:
    errors = True

# ---------------------------------------------------------------------------
# The niri configuration of the skel, as the installer leaves it: config.kdl
# on its own, and with workspace-sorting.kdl, which the option that sorts and
# tidies up the workspaces adds to it.
# ---------------------------------------------------------------------------

NIRI_SETTING = 'install-niri'
NIRI_CONFIG = '/etc/skel/.config/niri/config.kdl'
SORTING_SETTING = 'enable-niri-workspace-sorting'
SORTING_CONFIG = '/etc/skel/.config/niri/workspace-sorting.kdl'

# One key binding, which the files of the skel write on a line of its own.
NIRI_BIND_RE = re.compile(r'(?P<key>[\w+]+)(?P<props>(?:\s+[\w-]+=(?:"[^"]*"|[\w.]+))*)\s*\{\s*(?P<action>.+?);\s*\}')
NIRI_MODIFIERS = {'mod', 'super', 'ctrl', 'shift', 'alt', 'iso_level3_shift', 'iso_level5_shift'}


def named_setting(all_settings, name):
    return next((s for s in all_settings if s.get('name') == name), {})


def installed_niri_config(all_settings, sorting, workdir, backwards=False):
    """The directory of the niri configuration as the installer leaves it in the skel, below WORKDIR, with or without the option SORTING_SETTING.

    The installer copies the files of every enabled setting and then runs the
    lines of their early-chroot-script, setting by setting, in an order it
    does not define; BACKWARDS runs them in the opposite order.
    """
    root = tempfile.mkdtemp(dir=workdir)
    enabled = [named_setting(all_settings, name) for name in [NIRI_SETTING] + [SORTING_SETTING] * sorting]
    for s in enabled:
        for f in s.get('files', []):
            if f.startswith(os.path.dirname(NIRI_CONFIG) + '/'):
                os.makedirs(os.path.dirname(root + f), exist_ok=True)
                shutil.copy(repo_path(f), root + f)
    for s in reversed(enabled) if backwards else enabled:
        script = "\n".join(s.get('early-chroot-script', [])).replace("/etc/skel/", root + "/etc/skel/")
        res = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True,
                             env=dict(os.environ, KEYBOARD_DELAY="250", KEYBOARD_RATE="40"))
        if res.returncode != 0:
            raise RuntimeError(f"early-chroot-script of '{s.get('name')}' failed: {res.stderr.strip()}")
    return os.path.dirname(root + NIRI_CONFIG)


def niri_config_lines(path):
    """The lines of the niri configuration at PATH, stripped and without comments, each include replaced by the lines of the file it names."""
    lines = []
    with open(path) as f:
        for line in map(str.strip, f):
            if line.startswith('include '):
                lines += niri_config_lines(os.path.join(os.path.dirname(path), shlex.split(line)[-1]))
            elif line and not line.startswith('//'):
                lines.append(line)
    return lines


def niri_key(text):
    """The key of a binding, independent of the order of its modifiers and of case, as niri takes it.

    Mod+Shift+Ctrl+Left and Mod+Ctrl+Shift+Left are the same key.
    """
    *modifiers, trigger = text.lower().split('+')
    if not set(modifiers) <= NIRI_MODIFIERS:
        raise ValueError(f"unknown modifier in the key {text}")
    return '+'.join(sorted(modifiers) + [trigger])


def niri_binds(lines):
    """The key bindings in LINES, as niri_config_lines() gives them: {key: (properties, action with its arguments)}.

    Like niri, it has a later binding replace an earlier one of the same key,
    which is how workspace-sorting.kdl takes over keys of config.kdl. A line
    between binds { and its } that is no binding raises ValueError, so that
    no key goes unchecked.
    """
    binds, inside = {}, False
    for line in lines:
        if line == 'binds {':
            inside = True
        elif inside and line == '}':
            inside = False
        elif inside:
            match = NIRI_BIND_RE.fullmatch(line)
            if match is None:
                raise ValueError(f"cannot read the key binding {line!r}")
            properties = dict(p.split('=', 1) for p in shlex.split(match['props']))
            binds[niri_key(match['key'])] = properties, shlex.split(match['action'])
    return binds


def niri_starts(lines):
    """The commands that niri runs at its start by LINES, as niri_config_lines() gives them, each as an argument list."""
    starts = []
    for line in lines:
        words = shlex.split(line) if line.startswith('spawn-') else ['']
        if words[0] == 'spawn-at-startup':
            starts.append(words[1:])
        elif words[0] == 'spawn-sh-at-startup':
            starts.append(['sh', '-c', words[1]])
    return starts


def check_niri_config_reading(out_errors):
    """What niri_binds() and niri_starts() make of the forms that a niri configuration can take.

    The checks below see the key bindings and the programs only through them.
    """
    lines = ['binds {', 'Mod+Shift+A { quit; }', 'Print allow-when-locked=true hotkey-overlay-title=null { screenshot; }', '}',
             'spawn-at-startup "waybar"', 'spawn-sh-at-startup "waybar -c ~/x"', 'binds {',
             'Shift+Mod+a repeat=false hotkey-overlay-title="A; B" { spawn "/bin/x" "a b"; }', '}']
    binds = {'mod+shift+a': ({'repeat': 'false', 'hotkey-overlay-title': 'A; B'}, ['spawn', '/bin/x', 'a b']),
             'print': ({'allow-when-locked': 'true', 'hotkey-overlay-title': 'null'}, ['screenshot'])}
    starts = [['waybar'], ['sh', '-c', 'waybar -c ~/x']]
    got = niri_binds(lines), niri_starts(lines)
    if got != (binds, starts):
        out_errors.append(f"❌ The niri configuration {lines!r} reads as {got!r}, expected {(binds, starts)!r}.")


def check_niri_programs(all_settings, out_errors):
    """Every program under /usr/lib/ditana/ that the niri configuration of the skel calls is shipped along with it.

    Mod+N opens the rename dialog, for instance. A key bound to a program
    that is not there does nothing visible: niri writes the error to the
    journal when it fails to start the program, and nothing appears on
    screen. workspace-sorting.kdl comes from the option that sorts the
    workspaces, so that option ships what it calls; config.kdl may call what
    any setting ships.
    """
    shipped = {NIRI_CONFIG: {f for s in all_settings for f in s.get('files', [])},
               SORTING_CONFIG: set(named_setting(all_settings, SORTING_SETTING).get('files', []))}
    for config, files in shipped.items():
        with open(repo_path(config)) as f:
            for program in sorted(set(DITANA_PROGRAM_RE.findall(f.read())) - files):
                out_errors.append(f"❌ {config} names {program}, which "
                                  f"{'no setting' if config == NIRI_CONFIG else SORTING_SETTING + ' does not'} "
                                  f"ship{'s' if config == NIRI_CONFIG else ''}.")


def check_niri_starts_waybar(all_settings, starts, workdir, out_errors):
    """niri starts waybar once, with -c on niri.jsonc in the home of the user, and Wayfire starts it without arguments.

    Which of the two configurations waybar reads is settled by how it is
    started, so nothing has to find out about the desktop, and no file has to
    be swapped. The command runs as niri runs it, with a waybar that writes
    down its arguments: niri expands neither "~" nor a variable in an
    argument, only a shell does, and waybar does neither for the file that
    follows -c, so a plain spawn-at-startup would leave the user without a
    bar.
    """
    home = tempfile.mkdtemp(dir=workdir)
    write_file(os.path.join(home, "waybar"), '#!/bin/sh\nprintf "%s\\n" "$@" >> "$HOME/arguments"\n')
    os.chmod(os.path.join(home, "waybar"), 0o755)
    started = [command for command in starts if any('waybar' in word for word in command)]
    for command in started:
        try:
            subprocess.run([shutil.which(command[0], path=f"{home}:/usr/bin:/bin") or command[0]] + command[1:],
                           env={"HOME": home, "PATH": f"{home}:/usr/bin:/bin"}, timeout=HELPER_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            pass
    got = read_lines(os.path.join(home, "arguments"))
    expected = ["-c", home + WAYBAR_NIRI_CONFIG.removeprefix('/etc/skel')]
    if len(started) != 1 or got != expected:
        out_errors.append(f"❌ {NIRI_CONFIG} starts waybar through {started!r}, which gives it the arguments {got!r}; "
                          f"expected one start, with {expected!r}.")

    wayfire = [command for desktop, command in named_setting(all_settings, 'install-wayfire').get('autostart', [])
               if 'waybar' in command]
    if wayfire != ['/usr/bin/waybar']:
        out_errors.append(f"❌ install-wayfire starts waybar through {wayfire!r}, expected /usr/bin/waybar alone, which "
                          f"reads {WAYBAR_CONFIG}.")


def check_niri_validates(directories, out_errors):
    """niri itself takes the configuration, with and without the option that sorts the workspaces.

    A configuration with a mistake in it does not load, and niri starts with
    its built-in one, without Ditana's key bindings. That one starts waybar
    without -c, so the bar is the one of config.jsonc, whose taskbar shows
    the windows of every workspace. The KDL syntax check cannot tell whether
    niri knows a node, an action or a property, nor whether a file that is
    included is there.
    """
    if not shutil.which("niri"):
        skip("niri", "No niri here: skipping the validation of its configuration.", out_errors)
        return
    for label, directory in directories.items():
        ok, message = run_check(["niri", "validate", "-c", os.path.join(directory, os.path.basename(NIRI_CONFIG))])
        if not ok:
            out_errors.append(f"❌ niri does not take its configuration {label}: {message.strip()}")


NAMED_WORKSPACES = '/usr/lib/ditana/named-workspaces.py'
ROW_ORDER = '/usr/lib/ditana/row-order.py'
MOVE_COLUMN = '/usr/lib/ditana/move-column.py'
NIRI_STATE = '/usr/lib/ditana/niri_state.py'
SORTING_FILES = {SORTING_CONFIG, NAMED_WORKSPACES, ROW_ORDER, MOVE_COLUMN, NIRI_STATE}

# The keys that the option adds, with what they start. niri moves a column
# into a new workspace by itself (since niri-git r322), and move-column.py
# sees to the name of the workspace the column leaves, as for every other
# move.
SORTING_KEYS = {
    'Mod+Shift+N': [ROW_ORDER, 'toggle-priority'],
    'Mod+Ctrl+Shift+Page_Up': [MOVE_COLUMN, 'move-column-to-new-workspace-above'],
    'Mod+Ctrl+Shift+Page_Down': [MOVE_COLUMN, 'move-column-to-new-workspace-below'],
    'Mod+Ctrl+Shift+I': [MOVE_COLUMN, 'move-column-to-new-workspace-above'],
    'Mod+Ctrl+Shift+U': [MOVE_COLUMN, 'move-column-to-new-workspace-below'],
}
# The actions of niri that can take the last window out of a workspace.
MOVES_ELSEWHERE_RE = re.compile(r'move-(?:column|window)-.*(?:workspace|monitor)')


def check_sorting_setting(all_settings, out_errors):
    """The option stands beside niri in the dialog, only where niri is installed, is off unless chosen, and brings all it needs.

    row-order.py watches every key, so nobody gets it without having chosen
    it. Its files come with the option alone: where it is off, the programs
    are not there either. niri_state.py is the module that the others import,
    and a helper without it ends at once, without a word on screen, as does
    one without python. Without python-jeepney, row-order.py runs and sorts
    nothing.
    """
    niri, option = named_setting(all_settings, NIRI_SETTING), named_setting(all_settings, SORTING_SETTING)
    for field, want in (('dialog-name', niri.get('dialog-name')), ('available', f'`{NIRI_SETTING}`'),
                        ('default-value', False)):
        if option.get(field) != want:
            out_errors.append(f"❌ Setting '{SORTING_SETTING}' has {field} {option.get(field)!r}, expected {want!r}.")
    if set(option.get('files', [])) != SORTING_FILES:
        out_errors.append(f"❌ Setting '{SORTING_SETTING}' ships {sorted(option.get('files', []))!r}, expected "
                          f"{sorted(SORTING_FILES)!r}.")
    for s in all_settings:
        also = sorted(SORTING_FILES & set(s.get('files', [])))
        if also and s is not option:
            out_errors.append(f"❌ Setting '{s.get('name')}' ships {also!r}, which come with '{SORTING_SETTING}' alone.")
    missing = {'python', 'python-jeepney'} - set(option.get('arch-packages', []))
    if missing:
        out_errors.append(f"❌ Setting '{SORTING_SETTING}' does not install {', '.join(sorted(missing))}.")


def check_sorting_description(all_settings, out_errors):
    """The help text of the option says that a program gets every key press, how, and what it keeps of it.

    A program that learns about every key, passwords included, is nothing to
    find out about later. The installer shows the text on the console, whose
    Terminus fonts lack the star that marks a workspace, so the text says
    "star".
    """
    text = named_setting(all_settings, SORTING_SETTING).get('long-description', '')
    for phrase in ("accessibility interface", "every key press", "passwords", ROW_ORDER,
                   "keeps only in which workspace something was typed"):
        if phrase not in text:
            out_errors.append(f"❌ The long-description of '{SORTING_SETTING}' does not say {phrase!r}: it has to state "
                              f"how the sorting learns about every key press and what it keeps of it.")
    if "★" in text:
        out_errors.append(f"❌ The long-description of '{SORTING_SETTING}' holds a ★, which the fonts of the "
                          f"installer's console lack.")


def check_sorting_off(lines, out_errors):
    """Without the option, niri runs and binds nothing of it: its key bindings are niri's own, and the new keys are free."""
    names = {os.path.basename(f) for f in SORTING_FILES}
    for line in lines:
        if any(name in line for name in names):
            out_errors.append(f"❌ Without '{SORTING_SETTING}', the niri configuration still has the line {line!r}.")
    binds = niri_binds(lines)
    for key in SORTING_KEYS:
        if niri_key(key) in binds:
            out_errors.append(f"❌ Without '{SORTING_SETTING}', {key} is bound to {binds[niri_key(key)][1]!r}.")


def check_sorting_on(off, on, out_errors):
    """With the option, its two watchers run, its keys are bound, and every key that moves a column elsewhere does it through move-column.py.

    OFF and ON are the lines of the niri configuration without and with the
    option. A key that still moved a column by niri's own action could leave
    an empty workspace with a name behind, which nothing would ever remove:
    named-workspaces.py sees such a move as one that move-column.py has taken
    care of. Whatever else config.kdl binds stays as it is, and so does the
    action behind each of those keys, so that a key added to config.kdl one
    day, or changed there, needs its counterpart in workspace-sorting.kdl.
    """
    expected = {key: ['spawn', MOVE_COLUMN] + action if MOVES_ELSEWHERE_RE.match(action[0]) else action
                for key, (_, action) in niri_binds(off).items()}
    expected.update({niri_key(key): ['spawn'] + command for key, command in SORTING_KEYS.items()})
    got = {key: action for key, (_, action) in niri_binds(on).items()}
    for key in sorted(set(expected) | set(got)):
        if got.get(key) != expected.get(key):
            out_errors.append(f"❌ With '{SORTING_SETTING}', {key} is bound to {got.get(key)!r}, expected "
                              f"{expected.get(key)!r}.")
    starts = [command[-1] for command in niri_starts(on) if command not in niri_starts(off)]
    if sorted(starts) != sorted([NAMED_WORKSPACES, ROW_ORDER]):
        out_errors.append(f"❌ With '{SORTING_SETTING}', niri starts {starts!r} in addition, expected "
                          f"{NAMED_WORKSPACES} and {ROW_ORDER}, each once.")


def check_sorting_repeats(off, on, out_errors):
    """No key of the option repeats while it is held down, and the mouse wheel keeps the pause between two steps that it has without it.

    niri repeats a key binding like the keyboard does a letter, at the rate
    chosen during installation, unless told otherwise. Here every repetition
    would start another program, and Mod+Shift+N would leave the mark on or
    off as it happens.
    """
    without = niri_binds(off)
    for key, (properties, action) in niri_binds(on).items():
        if action[0] != 'spawn' or action[1] not in SORTING_FILES:
            continue
        if 'scroll' in key:
            want = {'cooldown-ms': without[key][0].get('cooldown-ms')} if key in without else {}
        else:
            want = {'repeat': 'false'}
        got = {name: properties.get(name) for name in want}
        if got != want:
            out_errors.append(f"❌ With '{SORTING_SETTING}', {key} has {got!r}, expected {want!r}.")


def check_sorting_hotkey_list(on, out_errors):
    """The list of hotkeys on Mod+F1 shows what the option adds, under titles, and goes on showing what it showed before.

    niri lists every key with Mod that starts a program: under its title, not
    at all where the title is null, or else as the bare command, which tells
    nobody what it does. Keys that start the same program with the same
    arguments make one entry, so one of them carries the title. The keys of
    niri's own "Move Column to Workspace Down" and "... Up" start a program
    with the option, so niri would list both as not bound, unless
    hide-not-bound is set, and the titles of these keys take their place.
    The keys for the other monitors and for the workspaces by number are not
    in niri's list without the option either.
    """
    titles = {}
    for key, (properties, action) in niri_binds(on).items():
        if action[0] == 'spawn' and action[1] in SORTING_FILES and 'scroll' not in key:
            titles.setdefault(tuple(action[1:]), set()).add(properties.get('hotkey-overlay-title'))
    down, up = ((MOVE_COLUMN, f'move-column-to-workspace-{where}') for where in ('down', 'up'))
    listed = {tuple(command) for command in SORTING_KEYS.values()} | {down, up}
    for command, given in sorted(titles.items()):
        texts = {title for title in given if title not in (None, 'null')}
        if (command in listed) != bool(texts) or not given - {None}:
            out_errors.append(f"❌ The list of hotkeys shows the keys for {shlex.join(command)} "
                              f"{'as ' + repr(sorted(texts)) if texts else 'without a title' if None in given else 'not at all'}"
                              f", expected {'a title' if command in listed else 'hotkey-overlay-title=null'}.")
    for command, title in ((down, "Move Column to Workspace Down"), (up, "Move Column to Workspace Up")):
        if title not in titles.get(command, ()):
            out_errors.append(f"❌ The list of hotkeys lacks niri's own {title!r} for {shlex.join(command)}.")
    if 'hide-not-bound' not in on:
        out_errors.append(f"❌ {SORTING_CONFIG} does not set hide-not-bound, so the list of hotkeys shows niri's own "
                          f"moves to another workspace as not bound.")


def check_niri_config(all_settings, out_errors):
    check_niri_config_reading(out_errors)
    check_niri_programs(all_settings, out_errors)
    check_sorting_setting(all_settings, out_errors)
    check_sorting_description(all_settings, out_errors)
    with tempfile.TemporaryDirectory() as workdir:
        try:
            directories = {label: installed_niri_config(all_settings, sorting, workdir, backwards)
                           for label, sorting, backwards in (
                               (f"without '{SORTING_SETTING}'", False, False), (f"with '{SORTING_SETTING}'", True, False),
                               (f"with '{SORTING_SETTING}', its script run first", True, True))}
            off, on, reverse = (niri_config_lines(os.path.join(directory, os.path.basename(NIRI_CONFIG)))
                                for directory in directories.values())
            if reverse != on:
                out_errors.append(f"❌ The niri configuration with '{SORTING_SETTING}' depends on the order in which the "
                                  f"installer runs the settings, which it does not define.")
            check_niri_starts_waybar(all_settings, niri_starts(on), workdir, out_errors)
            check_sorting_off(off, out_errors)
            check_sorting_on(off, on, out_errors)
            check_sorting_repeats(off, on, out_errors)
            check_sorting_hotkey_list(on, out_errors)
        except (OSError, RuntimeError, ValueError) as e:
            out_errors.append(f"❌ The niri configuration as installed cannot be read: {e}")
        else:
            check_niri_validates(directories, out_errors)


print("🔍 Checking the niri configuration, with and without the option that sorts the workspaces...")
niri_config_errors = []
check_niri_config(settings, niri_config_errors)
for line in niri_config_errors:
    print(line)
if niri_config_errors:
    errors = True

# ---------------------------------------------------------------------------
# The tests of the helpers for niri's workspaces, in tests/.
#
# They run the helpers against a stand-in for niri and mostly wait: for a
# key to count, for the workspaces to settle, or long enough to see that
# nothing happens. So the tests of a file are dealt out to several processes
# that run side by side.
# ---------------------------------------------------------------------------

TESTS_DIR = 'tests'
# The interpreter that the helpers name in their first line. python-jeepney
# is installed for it, and not for the one of the virtual environment in which
# pre-commit runs this script.
HELPER_PYTHON = '/usr/bin/python3'
TESTS_PER_PROCESS = 25
TESTS_TIMEOUT = 300


def helper_test_names(path):
    """The tests in the file at PATH, as Class.test_name, in their order."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return [f"{definition.name}.{function.name}" for definition in tree.body if isinstance(definition, ast.ClassDef)
            for function in definition.body
            if isinstance(function, ast.FunctionDef) and function.name.startswith("test")]


def run_helper_tests(path, names):
    """Runs the tests NAMES of the file at PATH in a process of their own: (how many ran, how many skipped, output), or (0, 0, output) unless all went well.

    The doctests of the helper, which have no name here, run every time.
    """
    argv = [HELPER_PYTHON if os.path.exists(HELPER_PYTHON) else sys.executable, "-B", path]
    argv += [word for name in names for word in ("-k", f"*.{name}")]
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, start_new_session=True)
    try:
        output, _ = process.communicate(timeout=TESTS_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        output, _ = process.communicate()
        return 0, 0, f"{output}\nnot done after {TESTS_TIMEOUT} s"
    ran = re.search(r"^Ran (\d+) tests? in .*\n\nOK(?: \(skipped=(\d+)\))?$", output, re.M)
    if process.returncode != 0 or ran is None:
        return 0, 0, output
    return int(ran[1]), int(ran[2] or 0), output


def check_helper_tests(out_errors):
    """The tests in tests/ pass, every one of them.

    Each file there that is named test_*.py holds tests, and any that could
    not run would otherwise go unnoticed: the tests of how row-order.py
    watches the keyboard need python-jeepney and a D-Bus bus of their own,
    and skip without them, which counts as a skip of this script as well.
    """
    paths = sorted(os.path.join(TESTS_DIR, name) for name in os.listdir(TESTS_DIR) if re.fullmatch(r"test_.*\.py", name))
    shares = []
    for path in paths:
        names = helper_test_names(path)
        count = -(-len(names) // TESTS_PER_PROCESS)
        shares += [(path, names[i::count]) for i in range(count)]
        if not names:
            out_errors.append(f"❌ {path} holds no test.")
    with concurrent.futures.ThreadPoolExecutor(max(len(shares), 1)) as pool:
        results = list(pool.map(lambda share: run_helper_tests(*share), shares))
    skipped = 0
    for (path, names), (ran, skips, output) in zip(shares, results):
        skipped += skips
        if ran < len(names):
            out_errors.append(f"❌ {path}: " + (f"only {ran} of {len(names)} tests ran." if ran else "failed.") + "\n"
                              + output.strip())
    if skipped:
        skip("jeepney-dbus-daemon", f"No python-jeepney or no dbus-daemon here: skipping {skipped} tests of how "
             f"row-order.py watches the keyboard.", out_errors)


def check_tests_not_shipped(out_errors):
    """The tests stay in the repository: none lies in folders/, which the installer copies from, and no archive packs tests/."""
    tests = set(os.listdir(TESTS_DIR))
    for root, _, files in os.walk("folders"):
        out_errors += [f"❌ {os.path.join(root, name)} is a test. Tests belong in {TESTS_DIR}/, which is not shipped."
                       for name in files if name.startswith("test_") or name in tests]
    for path in WORKFLOWS:
        with open(path) as f:
            packed = re.search(r"tar czf (?:.*\\\n)*.*", f.read())
        if packed and re.search(rf"(?<!\S){TESTS_DIR}/?(?!\S)", packed[0]):
            out_errors.append(f"❌ {path} packs {TESTS_DIR}/ into the archive that the installer downloads.")


print("🔍 Running the tests of the helpers for niri's workspaces...")
helper_test_errors = []
check_helper_tests(helper_test_errors)
check_tests_not_shipped(helper_test_errors)
for line in helper_test_errors:
    print(line)
if helper_test_errors:
    errors = True

# ---------------------------------------------------------------------------
# The rules for the RAM disk apply exclusively to accounts created from the
# skeleton, and to no others.
#
# systemd-tmpfiles-setup.service executes within the user manager of each
# account, including that of a system account like greetd's greeter. Thus,
# the rules are contained in the skeleton, and only a home made from it
# holds them. The checks apply them using the actual systemd-tmpfiles,
# inside a stand-in root for an installed system.
# ---------------------------------------------------------------------------

RAMDISK_SETTINGS = ('install-ramdisk', 'install-ramdisk-thunar-bookmark')
SKELETON = '/etc/skel'
SKELETON_USER_HOME = 'home/user'
NOBODY = 65534
# The parameters by which systemd-tmpfiles-setup.service in a user manager
# starts systemd-tmpfiles.
USER_TMPFILES_SETUP = ('--user', '--create', '--remove', '--boot')


def runtime_dir(root):
    """The runtime directory below ROOT that logind creates for an account with the uid of this process."""
    return os.path.join(root, "run/user", str(os.getuid()))


def ramdisk_root(all_settings, workdir):
    """A stand-in below WORKDIR for the root of an installed system that holds a home made from the skeleton.

    The files of RAMDISK_SETTINGS lie at their targets, as the installer
    copies them; a file missing from folders/ is left out, since the check
    of referenced files reports it. home/user is a copy of etc/skel, as
    useradd -m makes it, and runtime_dir() exists, as logind creates it
    for a session. The path it returns runs through no symbolic link, for
    the reason check_ramdisk_below_link gives.
    """
    root = os.path.realpath(tempfile.mkdtemp(dir=workdir))
    for s in all_settings:
        if s.get('name') not in RAMDISK_SETTINGS:
            continue
        for target in s.get('files', []):
            if os.path.isfile(repo_path(target)):
                path = os.path.join(root, target.lstrip("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                shutil.copy(repo_path(target), path)
    skeleton = os.path.join(root, SKELETON.lstrip("/"))
    home = os.path.join(root, SKELETON_USER_HOME)
    if os.path.isdir(skeleton):
        shutil.copytree(skeleton, home)
    else:
        os.makedirs(home)
    os.makedirs(runtime_dir(root), mode=0o700)
    return root


def user_tmpfiles_setup(tmpfiles, root, home):
    """Runs TMPFILES as systemd-tmpfiles-setup.service does in the user manager of an account whose home is HOME.

    The environment is built from scratch: HOME, XDG_RUNTIME_DIR from
    runtime_dir(), and XDG_CONFIG_DIRS and XDG_DATA_DIRS, which put
    ROOT/etc, ROOT/usr/local/share and ROOT/usr/share in the search path in
    place of /etc, /usr/local/share and /usr/share. Neither the rules of the
    machine running the checks nor the XDG_CONFIG_HOME and XDG_DATA_HOME of
    its user get in. --root would be the direct way, but systemd-tmpfiles
    refuses it together with --user: "Combination of --user and --root= is
    not supported."
    """
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": home,
        "XDG_RUNTIME_DIR": runtime_dir(root),
        "XDG_CONFIG_DIRS": os.path.join(root, "etc"),
        "XDG_DATA_DIRS": os.path.join(root, "usr/local/share") + ":" + os.path.join(root, "usr/share"),
    }
    return subprocess.run([tmpfiles, *USER_TMPFILES_SETUP], env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)


def tree_state(root):
    """Every path below ROOT, with its type and mode, and with the target of a symlink or the content of a file."""
    state = {}
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = os.path.join(directory, name)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                detail = os.readlink(path)
            elif stat.S_ISREG(info.st_mode):
                with open(path, "rb") as f:
                    detail = f.read()
            else:
                detail = None
            state[os.path.relpath(path, root)] = (stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), detail)
    return state


def check_ramdisk_system_account(tmpfiles, all_settings, workdir, out_errors):
    """For an account whose home is /, such as greetd's greeter, the RAM disk rules create nothing and report nothing.

    From /usr/share/user-tmpfiles.d the rules ran in the user manager of
    every account. For the greeter the link became /RAMDisk, and each boot
    left "systemd-tmpfiles: Failed to create symlink '/RAMDisk': Permission
    denied" in the journal as an error; the - behind the type changes the
    exit status, not the message. The account is not created from the
    skeleton, so the rules must not reach it at all. Here the stand-in root
    is the home as well, as / is the greeter's, and it can be written to: a
    rule that reached the account leaves a path behind even where its run
    reports nothing, as when the checks run as root.
    """
    root = ramdisk_root(all_settings, workdir)
    before = tree_state(root)
    run = user_tmpfiles_setup(tmpfiles, root, root)
    after = tree_state(root)
    changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
    label = "systemd-tmpfiles in the user manager of an account whose home is /"
    if run.returncode != 0 or run.stdout or run.stderr:
        out_errors.append(f"❌ {label} exited with {run.returncode} and printed {run.stdout + run.stderr!r}; "
                          f"expected exit status 0 and no output.")
    if changed:
        out_errors.append(f"❌ {label} created or changed {', '.join(changed)}; expected nothing.")


def check_ramdisk_skeleton_user(tmpfiles, all_settings, workdir, out_errors):
    """A user whose home was made from the skeleton still gets the RAM disk, the link ~/RAMDisk to it and its bookmark.

    The RAM disk is the directory ramdisk in the runtime directory, with
    mode 0700. The bookmarks file of GTK, which Thunar shows in its side
    pane, holds the one line "file://HOME/RAMDisk RAM Disk". Moving the
    rules out of /usr/share/user-tmpfiles.d must not cost the user created
    by the installer any of this, and the rules still run without a word.
    """
    root = ramdisk_root(all_settings, workdir)
    home = os.path.join(root, SKELETON_USER_HOME)
    ramdisk = os.path.join(runtime_dir(root), "ramdisk")
    link = os.path.join(home, "RAMDisk")
    bookmarks = os.path.join(home, ".config/gtk-3.0/bookmarks")
    run = user_tmpfiles_setup(tmpfiles, root, home)
    label = "systemd-tmpfiles in the user manager of a user created from the skeleton"
    if run.returncode != 0 or run.stdout or run.stderr:
        out_errors.append(f"❌ {label} exited with {run.returncode} and printed {run.stdout + run.stderr!r}; "
                          f"expected exit status 0 and no output.")
    mode = stat.S_IMODE(os.lstat(ramdisk).st_mode) if os.path.isdir(ramdisk) else None
    if mode is None or os.path.islink(ramdisk):
        out_errors.append(f"❌ {label} created no directory {os.path.relpath(ramdisk, root)}.")
    elif mode != 0o700:
        out_errors.append(f"❌ {label} created {os.path.relpath(ramdisk, root)} with mode {mode:04o}; expected 0700.")
    target = os.readlink(link) if os.path.islink(link) else None
    if target != ramdisk:
        found = "as no link" if target is None else f"linking to {target}"
        out_errors.append(f"❌ {label} left {os.path.relpath(link, root)} {found}; expected a link to {ramdisk}.")
    expected = [f"file://{home}/RAMDisk RAM Disk"]
    if not os.path.isfile(bookmarks):
        out_errors.append(f"❌ {label} created no {os.path.relpath(bookmarks, root)}.")
    else:
        with open(bookmarks) as f:
            lines = f.read().splitlines()
        if lines != expected:
            out_errors.append(f"❌ {label} wrote {lines!r} to {os.path.relpath(bookmarks, root)}; "
                              f"expected {expected!r}.")


def check_ramdisk_below_link(tmpfiles, all_settings, workdir, out_errors):
    """Both checks above still pass where the path to the stand-in root runs through a symbolic link that is not root's.

    TMPDIR may name such a link, say ~/tmp leading to another disk, and the
    stand-in roots then lie below it. systemd-tmpfiles takes the step from
    an absolute link that an account other than root owns to / for an
    unsafe path transition and goes no further, and the - behind the type
    of each RAM disk rule makes it do so without a word and with exit
    status 0. The check of a user created from the skeleton then found
    neither the RAM disk nor ~/RAMDisk nor the bookmarks and blamed the
    rules, and the check of an account whose home is / let
    ditana-ramdisk.conf pass even from /usr/share/user-tmpfiles.d, as it
    could create nothing there either. So ramdisk_root() resolves the path.
    Here WORKDIR/link leads to WORKDIR/target, and it is absolute, since a
    relative link within one directory is a safe step. Where the checks
    run as root, as in CI, the link is handed to nobody, since a link of
    root's own is a safe step too, and where no other uid is mapped, as
    for uid 0 in a user namespace of one uid, the check skips. It runs only
    where both checks pass in WORKDIR itself, as it would otherwise just
    repeat what they found.
    """
    target = os.path.join(workdir, "target")
    link = os.path.join(workdir, "link")
    os.mkdir(target)
    os.symlink(os.path.abspath(target), link)
    if os.getuid() == 0:
        try:
            os.lchown(link, NOBODY, -1)
        except OSError:
            skip("other-account", "No account but root can own a symbolic link here: skipping the RAM disk checks "
                 "below a link that another account owns.", out_errors)
            return
    found = []
    check_ramdisk_system_account(tmpfiles, all_settings, link, found)
    check_ramdisk_skeleton_user(tmpfiles, all_settings, link, found)
    owner = os.lstat(link).st_uid
    out_errors.extend(f"❌ Below a symbolic link that uid {owner} owns, {line.removeprefix('❌ ')}" for line in found)


def check_ramdisk(all_settings, out_errors):
    """Applies the RAM disk rules of RAMDISK_SETTINGS with the real systemd-tmpfiles, and skips where it is missing.

    The checks find the rules through the files of these settings. Under
    another name a setting would ship nothing into the stand-in root, and
    the check for an account whose home is / would pass for want of rules
    rather than because they stay out of its reach, so a missing name is an
    error of its own.
    """
    names = {s.get('name') for s in all_settings}
    missing = [name for name in RAMDISK_SETTINGS if name not in names]
    if missing:
        out_errors.append(f"❌ No setting is named {' or '.join(missing)}, whose RAM disk rules these checks apply.")
        return
    tmpfiles = shutil.which("systemd-tmpfiles")
    if tmpfiles is None:
        skip("systemd-tmpfiles", "No systemd-tmpfiles here: skipping the checks of what the RAM disk rules create for "
             "an account whose home is / and for a user created from the skeleton.", out_errors)
        return
    with tempfile.TemporaryDirectory() as workdir:
        found = []
        check_ramdisk_system_account(tmpfiles, all_settings, workdir, found)
        check_ramdisk_skeleton_user(tmpfiles, all_settings, workdir, found)
        if not found:
            check_ramdisk_below_link(tmpfiles, all_settings, workdir, found)
        out_errors.extend(found)


print("🔍 Checking what the RAM disk rules create in the user manager of each account...")
ramdisk_errors = []
check_ramdisk(settings, ramdisk_errors)
for line in ramdisk_errors:
    print(line)
if ramdisk_errors:
    errors = True

# ---------------------------------------------------------------------------
# Each shell script included with Ditana must successfully pass shellcheck.
# ---------------------------------------------------------------------------

# Scripts that failed shellcheck at the time this check was introduced. The
# list can only decrease in size: all other shell scripts that are shipped
# must pass.
SHELLCHECK_PENDING = {
    "folders/etc/profile.d/ditana-bash-setup.sh",
    "folders/usr/lib/ditana/create-debug-user",
    "folders/usr/lib/ditana/flatpak-finalize",
    "folders/usr/lib/ditana/flatpak-show-progress",
    "folders/usr/lib/ditana/print-system-load",
    "folders/usr/lib/ditana/start-xfce4-greetd",
    "folders/usr/lib/ditana/xfce-first-login",
    "folders/usr/local/bin/brave",
}


def shell_interpreter(path):
    with open(path, "rb") as f:
        first = f.readline().decode(errors="replace").strip()
    if not first.startswith("#!"):
        return None
    words = first[2:].split()
    if words and os.path.basename(words[0]) == "env":
        words = words[1:]
    name = os.path.basename(words[0]) if words else None
    return name if name in ("sh", "bash") else None


print("🔍 Running shellcheck on shipped shell scripts...")
for path in sorted(referenced_files):
    if shell_interpreter(path) is None:
        continue
    ok, msg = run_check(["shellcheck", "--norc", "-s", "bash", "--enable=require-double-brackets",
                         "-e", "SC2129,SC1091,SC2219,SC2207,SC2145", path])
    if path in SHELLCHECK_PENDING:
        if ok:
            print(f"❌ {path} passes shellcheck now; remove it from SHELLCHECK_PENDING in validate-logic.py.")
            errors = True
    elif not ok:
        print(f"❌ Shellcheck failed for {path}:\n{msg.strip()}")
        errors = True

# ---------------------------------------------------------------------------
# Each setting that ships a Python script installs python alongside it.
# ---------------------------------------------------------------------------


def python_script(path):
    """Whether the file at PATH begins with a #! line that runs Python."""
    with open(path, "rb") as f:
        first = f.readline().decode(errors="replace")
    words = first[2:].split() if first.startswith("#!") else []
    if words and os.path.basename(words[0]) == "env":
        words = [w for w in words[1:] if not w.startswith("-")]
    return bool(words) and os.path.basename(words[0]).startswith("python")


def check_python_helpers(all_settings, out_errors):
    """A setting that ships a Python script installs python along with it.

    The workspace helper and the rename dialog are Python scripts. Today
    python reaches every Wayland session anyway: uwsm depends on it, and
    under niri so does niri-settings-git. But those are dependencies of
    other packages, which an update of them can drop, and a script whose
    interpreter is missing fails without a word on screen: waybar hides the
    module whose helper does not start, and a key bound to the rename
    dialog does nothing visible.
    """
    for s in all_settings:
        for target in s.get('files', []):
            path = repo_path(target)
            if os.path.isfile(path) and python_script(path) and "python" not in s.get('arch-packages', []):
                out_errors.append(f"❌ Setting '{s.get('name')}' ships the Python script {target} "
                                  f"without installing python.")


print("🔍 Checking that settings shipping Python scripts install python...")
python_errors = []
check_python_helpers(settings, python_errors)
for line in python_errors:
    print(line)
if python_errors:
    errors = True

# ---------------------------------------------------------------------------
# Files that pacman does not ever extract.
#
# A setting enters NoExtract patterns into /etc/pacman.conf by invoking
# /usr/lib/ditana/no-extract within its chroot-script, and ships the helper
# itself. block-localsearch utilizes it to keep localsearch from starting. The
# helper runs here on a copy of the [options] section from Arch's pacman.conf,
# situated within a temporary root, and the patterns are evaluated against the
# file lists of the current repositories. pacman compares a pattern using
# fnmatch(3) with no flags, permitting * to match a slash as well, against the
# path inside the package, which does not include a leading slash; it reads the
# list from the end, with the first matching pattern determining the outcome,
# and a leading ! turns that match into an exception.
# ---------------------------------------------------------------------------

NO_EXTRACT = '/usr/lib/ditana/no-extract'
BLOCK_LOCALSEARCH = 'block-localsearch'
LOCALSEARCH = 'localsearch'
LOCALSEARCH_ENTRY_DIRS = ('usr/lib/systemd/user/', 'usr/share/dbus-1/services/', 'etc/xdg/autostart/')
# Each package, one of its dependencies, and the setting whose NoExtract
# patterns rest on that dependency: install-niri installs
# xdg-desktop-portal-gnome, which brings nautilus, and nautilus brings
# localsearch.
NAUTILUS_DEPENDENCIES = (
    ("xdg-desktop-portal-gnome", "nautilus", "install-niri"),
    ("nautilus", LOCALSEARCH, BLOCK_LOCALSEARCH),
)
# The same single listing of the file lists yields the user units of these
# packages: install-desktop-environment stops the portal frontend and the user
# units of the portal backends at every login, and it stops nautilus via the
# transient unit under which dbus-broker runs it, provided nautilus does not
# bring its own user unit. It stops and resets the user units of the notification
# daemons as well. The checks for those lines follow the routing checks.
USER_UNIT_DIR = 'usr/lib/systemd/user/'
PORTAL_FRONTEND = 'xdg-desktop-portal'
PORTAL_BACKENDS = ('xdg-desktop-portal-gtk', 'xdg-desktop-portal-gnome', 'xdg-desktop-portal-wlr',
                   'xdg-desktop-portal-cosmic')
NAUTILUS = 'nautilus'
# The notification daemon of each desktop, with the setting that installs it and
# the user unit it runs under, in the order in which the login-commands stop
# them. cosmic-notifications has no unit: cosmic-session starts it itself.
NOTIFICATION_DAEMONS = (
    ('install-xfce', 'xfce4-notifyd', 'xfce4-notifyd.service'),
    ('install-niri-or-wayfire', 'mako', 'mako.service'),
    ('install-cosmic', 'cosmic-notifications', None),
)
USER_UNIT_PACKAGES = (PORTAL_FRONTEND, *PORTAL_BACKENDS, NAUTILUS,
                      *(package for _, package, _ in NOTIFICATION_DAEMONS))
ARCH_MIRRORLIST = '/etc/pacman.d/mirrorlist'
DITANA_MIRRORLIST = '/etc/pacman.d/ditana-mirrorlist'
REPO_SYNC_TIMEOUT = 600

# The duration allowed for the processes of a pacman run to terminate following
# SIGTERM, and then again following SIGKILL.
STOP_GRACE = 5

# The environment variable that marks the processes associated with a single
# pacman run. Every process from the run inherits it, faked included.
RUN_MARKER = 'DITANA_VALIDATE_RUN'

# The [options] section found in /etc/pacman.conf, as provided by pacman 7.1.0.
ARCH_PACMAN_OPTIONS = """\
[options]
# The following paths are commented out with their default values listed.
# If you wish to use different paths, uncomment and update the paths.
#RootDir     = /
#DBPath      = /var/lib/pacman/
#CacheDir    = /var/cache/pacman/pkg/
#LogFile     = /var/log/pacman.log
#GPGDir      = /etc/pacman.d/gnupg/
#HookDir     = /etc/pacman.d/hooks/
HoldPkg     = pacman glibc
#XferCommand = /usr/bin/curl -L -C - -f -o %o %u
#XferCommand = /usr/bin/wget --passive-ftp -c -O %o %u
#CleanMethod = KeepInstalled
Architecture = auto

# Pacman won't upgrade packages listed in IgnorePkg and members of IgnoreGroup
#IgnorePkg   =
#IgnoreGroup =

#NoUpgrade   =
#NoExtract   =

# Misc options
#UseSyslog
#Color
#NoProgressBar
CheckSpace
#VerbosePkgLists
ParallelDownloads = 5
DownloadUser = alpm
#DisableSandboxFilesystem
#DisableSandboxSyscalls

# By default, pacman accepts packages signed by keys that its local keyring
# trusts (see pacman-key and its man page), as well as unsigned packages.
SigLevel    = Required DatabaseOptional
LocalFileSigLevel = Optional
#RemoteFileSigLevel = Required
"""
ARCH_NO_EXTRACT_LINE = "#NoExtract   =\n"

# The pacman.conf files that the helper runs on, each featuring the line below
# which the patterns are placed: Arch's default one, and another that lacks
# the line "#NoExtract", where they are positioned directly beneath
# "[options]".
NO_EXTRACT_CONFS = (
    ("Arch's pacman.conf", ARCH_PACMAN_OPTIONS, ARCH_NO_EXTRACT_LINE),
    ("a pacman.conf without #NoExtract", ARCH_PACMAN_OPTIONS.replace(ARCH_NO_EXTRACT_LINE, ""), "[options]\n"),
)

# What the local database of pacman within the test root says each installed
# package owns, excluding directories. The first four entries detail the
# files they really install: the entry points of localsearch, the Wayland
# session of xfce4-session, and the D-Bus service of nautilus for
# org.freedesktop.FileManager1 together with its launcher, which need to be
# deleted, and alongside these the other files of the four, including the
# GSettings schema of localsearch and the D-Bus service of nautilus under its
# own name, which must be preserved. The last one belongs to the calls made
# by the check itself.
NO_EXTRACT_PACKAGES = {
    "localsearch-3.12.0-1": [
        "etc/xdg/autostart/localsearch-3.desktop",
        "usr/bin/localsearch",
        "usr/lib/systemd/user/localsearch-3.service",
        "usr/lib/systemd/user/localsearch-control-3.service",
        "usr/lib/systemd/user/localsearch-writeback-3.service",
        "usr/share/dbus-1/services/org.freedesktop.LocalSearch3.Control.service",
        "usr/share/dbus-1/services/org.freedesktop.LocalSearch3.Writeback.service",
        "usr/share/dbus-1/services/org.freedesktop.LocalSearch3.service",
        "usr/share/dbus-1/services/org.freedesktop.Tracker3.Miner.Files.Control.service",
        "usr/share/dbus-1/services/org.freedesktop.Tracker3.Miner.Files.service",
        "usr/share/dbus-1/services/org.freedesktop.Tracker3.Writeback.service",
        "usr/share/glib-2.0/schemas/org.freedesktop.Tracker3.Miner.Files.gschema.xml",
    ],
    "tinysparql-3.12.0-1": [
        "usr/bin/tinysparql",
        "usr/lib/systemd/user/tinysparql-xdg-portal-3.service",
        "usr/share/dbus-1/services/org.freedesktop.portal.Tracker.service",
    ],
    "xfce4-session-4.20.4-1": [
        "usr/share/wayland-sessions/xfce-wayland.desktop",
        "usr/share/xsessions/xfce.desktop",
    ],
    "nautilus-51.2-1": [
        "usr/bin/nautilus",
        "usr/share/applications/nautilus-autorun-software.desktop",
        "usr/share/applications/org.gnome.Nautilus.desktop",
        "usr/share/dbus-1/services/org.freedesktop.FileManager1.service",
        "usr/share/dbus-1/services/org.gnome.Nautilus.service",
        "usr/share/glib-2.0/schemas/org.gnome.nautilus.gschema.xml",
    ],
    "ditana-no-extract-test-1-1": [
        "usr/share/ditana-no-extract-test/drop",
        "usr/share/ditana-no-extract-test/keep",
        "usr/share/ditana-no-extract-test/overlap",
        "usr/share/ditana-no-extract-test/sub/dir/drop",
    ],
}

# Files present in the test root that were not installed by any package. A
# pattern matches each of these, but they must remain nonetheless.
NO_EXTRACT_UNOWNED = [
    "etc/xdg/autostart/localsearch-local.desktop",
    "usr/share/ditana-no-extract-test/unowned",
]

LIBC = ctypes.CDLL(None)
LIBC.fnmatch.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
LIBC.fnmatch.restype = ctypes.c_int


def pacman_fnmatch(pattern, path):
    """fnmatch(3) without flags, the call pacman makes for a NoExtract pattern.

    Python's fnmatch module is no stand-in: it takes a backslash literally and
    knows neither [^...] nor [[:alpha:]].
    """
    return LIBC.fnmatch(os.fsencode(pattern), os.fsencode(path), 0) == 0


def pacman_glob(pattern):
    """PATTERN as pacman hands it to fnmatch: without a leading ! or backslash."""
    return pattern[1:] if pattern[:1] in ('!', '\\') else pattern


def noextract_blocks(patterns, path):
    """Whether pacman leaves PATH, which has no leading slash, out under the NoExtract list PATTERNS.

    This is _alpm_fnmatch_patterns of libalpm: the list is read from its end,
    the first pattern that matches decides, a leading ! makes it an
    exception, and a leading backslash is dropped, so that a pattern can
    begin with a literal !. It gave the same answer as
    alpm_option_match_noextract of libalpm 16 for every list of up to three
    patterns drawn from a pool covering these cases, on a set of paths.
    """
    for pattern in reversed(patterns):
        if pacman_fnmatch(pacman_glob(pattern), path):
            return not pattern.startswith('!')
    return False


def literal_prefix(pattern):
    """The part of PATTERN before its first wildcard or backslash.

    Every path the pattern matches begins with it, which lets a scan skip all
    other paths before it calls fnmatch.
    """
    return re.split(r'[*?\[\\]', pacman_glob(pattern), maxsplit=1)[0]


def no_extract_calls(all_settings, out_errors):
    """The calls of the NoExtract helper in the settings, as (setting, reason, patterns).

    A setting enters NoExtract patterns by a chroot-script line that calls the
    helper and does nothing else. The checks below know the patterns of a
    setting only through such calls, and they cannot tell whether another line
    enters any. So every other script line that names the helper or NoExtract
    is reported, whatever it does: patterns it entered would escape them.
    """
    calls = []
    for s in all_settings:
        name = s.get('name', 'unknown')
        for field in INTERP_LIST_FIELDS:
            for line in s.get(field, []):
                if NO_EXTRACT not in line and 'NoExtract' not in line:
                    continue
                try:
                    argv = shlex.split(line)
                except ValueError:
                    argv = []
                if (field == 'chroot-script' and not is_backtick_code(line.strip())
                        and len(argv) >= 3 and argv[0] == NO_EXTRACT):
                    calls.append((name, argv[1], argv[2:]))
                else:
                    out_errors.append(f"❌ Setting '{name}' -> {field} names NoExtract or {NO_EXTRACT} in a line "
                                      f"other than a chroot-script line '{NO_EXTRACT} REASON PATTERN...': {line!r}")
    return calls


def put_package_files(root):
    """Puts the files of NO_EXTRACT_PACKAGES on the disk below ROOT, as pacman extracts them."""
    for package, paths in NO_EXTRACT_PACKAGES.items():
        for path in paths:
            write_file(os.path.join(root, path), f"{package}\n")


def no_extract_root(workdir, conf):
    """A root holding CONF as its pacman.conf, and the files of NO_EXTRACT_PACKAGES and NO_EXTRACT_UNOWNED.

    The packages are in pacman's local database there, as pacman lists them:
    "%FILES%", then every directory with a trailing slash and every file, in
    sorted order, then an empty line.
    """
    root = tempfile.mkdtemp(dir=workdir)
    write_file(os.path.join(root, "etc/pacman.conf"), conf)
    for package, paths in NO_EXTRACT_PACKAGES.items():
        directories = {path[:i + 1] for path in paths for i, c in enumerate(path) if c == '/'}
        write_file(os.path.join(root, "var/lib/pacman/local", package, "files"),
                   "%FILES%\n" + "".join(f"{p}\n" for p in sorted(directories.union(paths))) + "\n")
    put_package_files(root)
    for path in NO_EXTRACT_UNOWNED:
        write_file(os.path.join(root, path), "no package\n")
    return root


def no_extract_orders(calls):
    """Every rotation of CALLS, forwards and backwards.

    Each call comes first and last at least once, and each pair of calls runs
    in both orders.
    """
    orders = []
    for sequence in (calls, calls[::-1]):
        for i in range(len(sequence)):
            order = sequence[i:] + sequence[:i]
            if order not in orders:
                orders.append(order)
    return orders


def expected_no_extract_conf(conf, anchor, order):
    """CONF after the calls in ORDER, and its NoExtract list, as the helper is to leave them.

    Each call enters the patterns that are not listed yet, below its reason
    and directly below the line ANCHOR, so that the latest call comes first; a
    call with nothing left to enter leaves the file alone.
    """
    entered, blocks = set(), []
    for _, reason, patterns in order:
        new = []
        for pattern in patterns:
            if pattern not in entered:
                entered.add(pattern)
                new.append(pattern)
        if new:
            blocks.insert(0, (reason, new))
    inserted = "".join(f"# {reason}\n" + "".join(f"NoExtract = {p}\n" for p in new) for reason, new in blocks)
    head, line, tail = conf.partition(anchor)
    return head + line + inserted + tail, [p for _, new in blocks for p in new]


def check_no_extract_helper(calls, workdir, out_errors):
    """The helper enters every pattern exactly once and deletes what packages have already extracted.

    Settings run their chroot-scripts in an order nobody guarantees, and
    several may enter the same pattern. The sed that xfce.kdl used before
    appended its line behind every line that began with NoExtract or
    #NoExtract, so n settings doing the same would have left 2^n - 1 lines.
    The calls of the settings run here together with two of the check's own,
    one that repeats one pattern from each call of the settings and one with
    an exception, in several orders and each order twice, on Arch's
    pacman.conf and on one without the line #NoExtract, where the helper
    enters the patterns below [options] instead of giving up. pacman.conf must
    then hold every pattern once, each call's new patterns below its reason; a
    file that an installed package put on the disk and that the list blocks
    must be gone, while every other file remains, also one that no package
    installed; and pacman-conf must read exactly these patterns back.

    Before the second round, the files of the packages are back on the disk,
    as a second pacstrap into the root would put them there: pacstrap
    extracts with the pacman.conf of the live system, so what the root's
    pacman.conf lists keeps nothing out. The helper has to remove them again,
    although every pattern is listed by then. A helper that deleted only the
    files of the patterns it entered itself would pass the first round all
    the same, since the first call that enters a pattern removes its files.
    """
    pacman_conf = shutil.which("pacman-conf")
    if pacman_conf is None:
        skip("pacman-conf", "No pacman-conf here: skipping the check that pacman reads what no-extract enters.",
             out_errors)
    own = [
        ("validate-logic.py, repeating", "Entered by validate-logic.py, mostly for the second time.",
         [patterns[0] for _, _, patterns in calls] + ["usr/share/ditana-no-extract-test/overlap*"]),
        ("validate-logic.py, with an exception", "Entered by validate-logic.py, with an exception.",
         ["usr/share/ditana-no-extract-test/*", "!usr/share/ditana-no-extract-test/keep"]),
    ]
    for conf_name, conf_text, anchor in NO_EXTRACT_CONFS:
        for order in no_extract_orders(calls + own):
            label = f"no-extract on {conf_name}, called by " + ", ".join(f"'{name}'" for name, _, _ in order)
            root = no_extract_root(workdir, conf_text)
            conf = os.path.join(root, "etc/pacman.conf")
            expected, listed = expected_no_extract_conf(conf_text, anchor, order)
            found = []
            for round_name in ("first", "second"):
                if round_name == "second":
                    put_package_files(root)
                for name, reason, patterns in order:
                    res = run_helper(NO_EXTRACT, [reason] + patterns, {"DITANA_ROOT": root})
                    if res is None:
                        found.append(f"❌ {label}: the call of '{name}' in the {round_name} round did not finish.")
                    elif res.returncode != 0 or res.stderr:
                        found.append(f"❌ {label}: the call of '{name}' in the {round_name} round ended with exit "
                                     f"status {res.returncode}: {res.stderr.decode(errors='replace').strip()!r}")
                with open(conf) as f:
                    content = f.read()
                if content != expected:
                    diff = "".join(difflib.unified_diff(expected.splitlines(True), content.splitlines(True),
                                                        "expected", "pacman.conf"))
                    found.append(f"❌ {label}: pacman.conf after the {round_name} round is not as expected:\n{diff}")
                for package, paths in NO_EXTRACT_PACKAGES.items():
                    for path in paths:
                        gone = not os.path.lexists(os.path.join(root, path))
                        if gone and not noextract_blocks(listed, path):
                            found.append(f"❌ {label}: after the {round_name} round, {path} of {package} is gone, "
                                         f"although the list does not block it.")
                        elif not gone and noextract_blocks(listed, path):
                            found.append(f"❌ {label}: after the {round_name} round, {path} of {package} is still "
                                         f"there, although the list blocks it.")
                for path in NO_EXTRACT_UNOWNED:
                    if not os.path.lexists(os.path.join(root, path)):
                        found.append(f"❌ {label}: after the {round_name} round, {path} is gone, although no "
                                     f"package installed it.")
            if pacman_conf is not None:
                res = subprocess.run([pacman_conf, "--config", conf, "NoExtract"], capture_output=True, text=True)
                if res.returncode != 0 or res.stderr or res.stdout.splitlines() != listed:
                    found.append(f"❌ {label}: pacman-conf reads NoExtract as {res.stdout.splitlines()!r} (exit "
                                 f"status {res.returncode}, {res.stderr.strip()!r}), expected {listed!r}.")
            if found:
                out_errors.extend(found)
                break


def check_no_extract_shipped(all_settings, calls, out_errors):
    """Every setting that calls the helper ships it in its files.

    The installer copies only the files of the settings that are enabled.
    While block-localsearch alone shipped the helper, XFCE could not be
    installed without block-localsearch: the chroot-script of install-xfce
    called a helper that was not there.
    """
    shipping = {s.get('name', 'unknown') for s in all_settings if NO_EXTRACT in s.get('files', [])}
    for name in sorted({name for name, _, _ in calls} - shipping):
        out_errors.append(f"❌ Setting '{name}' calls {NO_EXTRACT} in its chroot-script without shipping it in its "
                          f"files.")


def cache_home():
    """$XDG_CACHE_HOME, or ~/.cache where it is unset, empty or relative, as the XDG Base Directory Specification has it."""
    path = os.environ.get("XDG_CACHE_HOME", "")
    return path if os.path.isabs(path) else os.path.join(os.path.expanduser("~"), ".cache")


def package_databases_path():
    """Where the private copy of the file lists stays between runs."""
    return os.path.join(cache_home(), "ditana-config", "package-databases")


def check_package_databases_path(out_errors):
    """The private copy of the file lists stays in the cache directory of the user, below ditana-config.

    It has to outlast the run, so that pacman -Fy fetches only the lists that
    changed on the mirror: extra.files alone is some 50 MB. The XDG Base
    Directory Specification puts it below $XDG_CACHE_HOME, and below ~/.cache
    where that is unset, empty or a relative path, which the specification
    says to ignore.
    """
    default = os.path.join(os.path.expanduser("~"), ".cache", "ditana-config", "package-databases")
    saved = os.environ.get("XDG_CACHE_HOME")
    try:
        for value, expected in (("/var/tmp/cache", "/var/tmp/cache/ditana-config/package-databases"),
                                (None, default), ("", default), ("cache", default)):
            if value is None:
                os.environ.pop("XDG_CACHE_HOME", None)
            else:
                os.environ["XDG_CACHE_HOME"] = value
            if package_databases_path() != expected:
                described = "unset" if value is None else f"set to {value!r}"
                out_errors.append(f"❌ With XDG_CACHE_HOME {described}, the private copy of the file lists would "
                                  f"be kept in {package_databases_path()}, not in {expected}.")
    finally:
        if saved is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = saved


def environment_pids(entry):
    """The processes whose environment holds ENTRY, NAME=VALUE as bytes."""
    pids = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/environ", "rb") as f:
                    if entry in f.read().split(b"\0"):
                        pids.append(int(name))
            except OSError:
                pass
    return pids


def process_names(entry):
    """The names of the processes whose environment holds ENTRY, sorted."""
    names = []
    for pid in environment_pids(entry):
        with contextlib.suppress(OSError), open(f"/proc/{pid}/comm") as f:
            names.append(f.read().strip())
    return sorted(names)


def stop_processes(entry):
    """Ends every process whose environment holds ENTRY; returns those that are still there after SIGTERM and SIGKILL.

    Each signal gets STOP_GRACE seconds, and a process that turns up in the
    meantime gets it too. SIGTERM comes first because faked removes its SysV
    message queues and semaphore only when it ends that way.
    """
    for sig in (signal.SIGTERM, signal.SIGKILL):
        signalled = set()
        deadline = time.monotonic() + STOP_GRACE
        while time.monotonic() < deadline:
            pids = set(environment_pids(entry))
            if not pids:
                return []
            for pid in pids - signalled:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            signalled |= pids
            time.sleep(0.02)
    return environment_pids(entry)


def run_contained(argv, timeout, stderr_path, on_line=None, env=None):
    """Runs ARGV, hands each line of its output to ON_LINE, and returns its exit status, or None if it did not finish within TIMEOUT seconds.

    None of its processes outlives the call, whether ARGV ends, times out or
    the caller fails. Under fakeroot that takes more than ending ARGV:
    fakeroot is a shell script that starts faked as a daemon in a session of
    its own and has a trap end it on exit, and SIGKILL runs no trap. When its
    timeout expired, subprocess.run killed just the script, and faked and
    pacman went on running. So every process of the run carries RUN_MARKER in
    its environment, which they all inherit, and whatever still carries it at
    the end is stopped. The stderr of ARGV goes to STDERR_PATH, or along with
    its output to ON_LINE where STDERR_PATH is None. ARGV starts with ENV
    where it is given, in place of the environment of this process, and
    RUN_MARKER goes into it all the same.

    Raises RuntimeError if a process of the run is still there after SIGKILL.
    """
    marker = secrets.token_hex(8)
    entry = f"{RUN_MARKER}={marker}".encode()
    expired = threading.Event()

    def expire():
        expired.set()
        stop_processes(entry)

    with (open(stderr_path, "wb") if stderr_path is not None else contextlib.nullcontext(subprocess.STDOUT)) as stderr:
        proc = subprocess.Popen(argv, env=dict(os.environ if env is None else env, **{RUN_MARKER: marker}),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr)
    timer = threading.Timer(timeout, expire)
    timer.start()
    try:
        for line in proc.stdout:
            if on_line is not None:
                on_line(line)
    finally:
        timer.cancel()
        timer.join()
        left = stop_processes(entry)
        proc.stdout.close()
        if not left:
            proc.wait()
    if left:
        raise RuntimeError(f"processes {left} of {shlex.join(argv)} are still there after SIGKILL")
    return None if expired.is_set() else proc.returncode


def last_line(path, fallback):
    """The last line of the file at PATH that is not blank, or FALLBACK."""
    with open(path, errors="replace") as f:
        lines = f.read().strip().splitlines()
    return lines[-1] if lines else fallback


def file_lists(dbpath, repos, workdir, on_entry, timeout=REPO_SYNC_TIMEOUT):
    """Brings the private copy of the file lists at DBPATH up to date and hands each line of pacman -Fl to ON_ENTRY.

    REPOS maps each repository to the line that names its servers, "Include
    = MIRRORLIST" or "Server = URL". ON_ENTRY gets each line of pacman -Fl
    --machinereadable as bytes: repository, package, version and path,
    separated by NUL. The file lists of the system are no basis: only root
    refreshes them, with pacman -Fy, and they may be weeks old. fakeroot lets
    pacman -Fy refresh a copy of its own without root. pacman -Fl reads
    nothing else, so the package databases of -Sy are not fetched. Nothing is
    installed from the copy, so it checks no signatures, which would need the
    keyring of root.

    The copy stays at DBPATH between runs, and pacman fetches a list only if
    it changed on the mirror. A mirror can answer with something that is no
    database at all, such as the login page of a hotel's network with status
    200: pacman -Fy keeps it, and pacman -Fl exits 0, lists nothing for that
    repository and says "Unrecognized archive format" on stderr only. So
    every repository has to turn up in the listing, and the list of one that
    does not is deleted. Kept, it would be all that pacman reads from then
    on, since the mirror answers 304 to a list that is newer than its own.

    Runs that share DBPATH take turns. A pacman stopped by a timeout leaves
    its lock db.lck behind, and every later -Fy would fail on it; while this
    run holds its own lock, no other pacman uses the copy, so a db.lck found
    then is stale.

    Returns None, or why there is no usable copy. Raises RuntimeError if
    pacman -Fl fails in another way.
    """
    try:
        os.makedirs(dbpath, exist_ok=True)
        lock = open(os.path.join(dbpath, "validate-logic.lock"), "w")
    except OSError as e:
        return f"no private copy of the file lists can be kept in {dbpath} ({e.strerror})"
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(dbpath, "db.lck"))
        config = os.path.join(workdir, "file-lists.conf")
        write_file(config, "[options]\nArchitecture = auto\nSigLevel = Never\n"
                   + "".join(f"\n[{repo}]\n{servers}\n" for repo, servers in repos.items()))
        stderr_path = os.path.join(workdir, "pacman.stderr")
        pacman = ["pacman", "--dbpath", dbpath, "--config", config]
        status = run_contained(["fakeroot", "--"] + pacman + ["--logfile", "/dev/null", "--disable-sandbox", "-Fy"],
                               timeout, stderr_path)
        if status is None:
            return f"pacman -Fy did not finish within {timeout} s"
        if status != 0:
            return f"pacman -Fy failed ({last_line(stderr_path, f'exit status {status}')})"
        listed = set()
        current = None

        def entry(line):
            nonlocal current
            if current is None or not line.startswith(current):
                current = line.partition(b"\0")[0] + b"\0"
                listed.add(os.fsdecode(current[:-1]))
            on_entry(line)

        status = run_contained(pacman + ["-Fl", "--machinereadable"], timeout, stderr_path, entry)
        if status is None:
            raise RuntimeError(f"pacman -Fl did not finish within {timeout} s")
        if status != 0:
            raise RuntimeError(f"pacman -Fl failed ({last_line(stderr_path, f'exit status {status}')})")
        unreadable = [repo for repo in repos if repo not in listed]
        for repo in unreadable:
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(dbpath, "sync", f"{repo}.files"))
        if unreadable:
            return (f"pacman cannot read the file lists of {', '.join(unreadable)} "
                    f"({last_line(stderr_path, 'it lists nothing for them')}), which are discarded")
    return None


class StandInMirrorHandler(http.server.SimpleHTTPRequestHandler):
    """Answers a request of pacman as the mode of its StandInMirror says."""

    PORTAL = b"<!DOCTYPE html>\n<html><body><form>Please log in to use this network.</form></body></html>\n"

    def __init__(self, request, client_address, server):
        super().__init__(request, client_address, server, directory=server.directory)

    def do_GET(self):
        mirror = self.server
        mirror.processes.append(process_names(mirror.probe))
        if mirror.mode == "serve":
            super().do_GET()
        elif mirror.mode == "portal":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(self.PORTAL)))
            self.end_headers()
            self.wfile.write(self.PORTAL)
        elif mirror.mode == "stall":
            mirror.released.wait()
        else:
            self.send_error(404)

    def log_request(self, code="-", size="-"):
        self.server.requests.append((self.path, int(code)))

    def log_message(self, format, *args):
        pass


class StandInMirror(http.server.ThreadingHTTPServer):
    """A mirror on 127.0.0.1 that pacman -Fy reaches over HTTP, answering as its mode says.

    "serve" serves the files in DIRECTORY and answers If-Modified-Since as a
    mirror does; "portal" answers every request with the login page of a
    network and status 200; "stall" answers nothing until the mirror is
    closed; "missing" answers 404. requests holds the path and the status of
    every answer, and processes, for every request, the names of the
    processes whose environment held the entry PROBE at that moment.
    """

    daemon_threads = True

    def __init__(self, directory, probe):
        super().__init__(("127.0.0.1", 0), StandInMirrorHandler)
        self.directory, self.probe, self.mode = directory, probe, "serve"
        self.requests, self.processes = [], []
        self.released = threading.Event()
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __exit__(self, *exc):
        self.released.set()
        self.shutdown()
        self.server_close()


@contextlib.contextmanager
def probe_entry():
    """An entry NAME=VALUE, as bytes, in the environment of every process started meanwhile.

    It tells the processes of one run apart from all others, independently of
    the marker that run_contained gives them.
    """
    name, value = "DITANA_VALIDATE_PROBE", secrets.token_hex(8)
    os.environ[name] = value
    try:
        yield f"{name}={value}".encode()
    finally:
        del os.environ[name]


def write_file_list_database(path, packages, mtime, desc=None):
    """A database of file lists such as pacman -Fy fetches, at PATH and with the modification time MTIME.

    It is a tar archive compressed with gzip that holds NAME-1-1/desc and
    NAME-1-1/files for each NAME in PACKAGES, which maps it to its paths.
    DESC maps a NAME to further fields of its desc, such as %DEPENDS%.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, paths in packages.items():
            fields = (desc or {}).get(name, "")
            for member, text in (("desc", f"%NAME%\n{name}\n\n%VERSION%\n1-1\n\n{fields}"),
                                 ("files", "%FILES%\n" + "".join(f"{p}\n" for p in paths) + "\n")):
                data = text.encode()
                info = tarfile.TarInfo(f"{name}-1-1/{member}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    os.utime(path, (mtime, mtime))


# The timeout that a run against a stand-in mirror that provides no response
# receives.
STAND_IN_TIMEOUT = 2


def stand_in_file_lists(workdir, mirror, dbpath, timeout=REPO_SYNC_TIMEOUT):
    """file_lists for a repository core on MIRROR: its problem, and the (package, path) pairs it listed."""
    lines = []
    try:
        problem = file_lists(dbpath, {"core": f"Server = {mirror.url}"}, workdir, lines.append, timeout)
    except RuntimeError as e:
        problem = str(e)
    return problem, sorted(tuple(os.fsdecode(line.rstrip(b"\n")).split("\0")[1::2]) for line in lines)


def check_file_lists_keep_copy(workdir, out_errors):
    """The private copy stays between runs, and pacman fetches a list again only when it changed on the mirror.

    A fresh copy on every run fetched all lists every time, extra.files alone
    some 50 MB. The first run against a stand-in mirror has to fetch
    core.files, the second must get 304 for it, and once the list on the
    mirror has changed, the third has to fetch and read the new one.
    """
    mirror_dir, dbpath = os.path.join(workdir, "keep-mirror"), os.path.join(workdir, "keep-copy")
    database = os.path.join(mirror_dir, "core.files")
    write_file_list_database(database, {"probe": ["usr/share/probe/one"]}, 1_700_000_000)
    with probe_entry() as probe, StandInMirror(mirror_dir, probe) as mirror:
        for run, status, listing in (("first", 200, [("probe", "usr/share/probe/one")]),
                                     ("second", 304, [("probe", "usr/share/probe/one")]),
                                     ("third", 200, [("probe", "usr/share/probe/two")])):
            if run == "third":
                write_file_list_database(database, {"probe": ["usr/share/probe/two"]}, 1_700_000_100)
            before = len(mirror.requests)
            problem, listed = stand_in_file_lists(workdir, mirror, dbpath)
            answers = mirror.requests[before:]
            if problem is not None or listed != listing or answers != [("/core.files", status)]:
                out_errors.append(f"❌ file_lists, {run} run against a mirror: returned {problem!r} and listed "
                                  f"{listed!r} after the answers {answers!r}, expected None and {listing!r} after "
                                  f"{[('/core.files', status)]!r}.")
                return


def check_file_lists_unreadable(workdir, out_errors):
    """A file list that pacman cannot read ends the checks against the repositories with a skip, and is discarded.

    A hotel's network answers every request with its login page until one
    logs in, and with status 200. pacman -Fy keeps the page as core.files,
    and pacman -Fl exits 0 and lists nothing, with "Unrecognized archive
    format" on stderr only; the checks reported every pattern as matching
    nothing then. The page is newer than the mirror's list, so kept, it would
    be all that pacman reads from then on, the mirror answering 304. The run
    against the portal has to name the problem and leave no core.files
    behind, and the next one, against the mirror, has to read its list.
    """
    mirror_dir, dbpath = os.path.join(workdir, "portal-mirror"), os.path.join(workdir, "portal-copy")
    write_file_list_database(os.path.join(mirror_dir, "core.files"), {"probe": ["usr/share/probe/one"]},
                             1_700_000_000)
    with probe_entry() as probe, StandInMirror(mirror_dir, probe) as mirror:
        mirror.mode = "portal"
        problem, listed = stand_in_file_lists(workdir, mirror, dbpath)
        if problem is None or not problem.startswith("pacman cannot read the file lists of core "):
            out_errors.append(f"❌ file_lists against a login page: returned {problem!r} and listed {listed!r}, "
                              f"not that pacman cannot read the file lists of core.")
        if os.path.exists(os.path.join(dbpath, "sync", "core.files")):
            out_errors.append("❌ file_lists against a login page kept the page as core.files.")
        mirror.mode = "serve"
        problem, listed = stand_in_file_lists(workdir, mirror, dbpath)
        if problem is not None or listed != [("probe", "usr/share/probe/one")]:
            out_errors.append(f"❌ file_lists against a mirror, after a login page: returned {problem!r} and "
                              f"listed {listed!r}, expected None and the list of the mirror.")


def check_file_lists_stop_after_timeout(workdir, out_errors):
    """No process of a run outlives its timeout, and the next run works.

    When its timeout expired, subprocess.run killed just the fakeroot script:
    faked, which fakeroot starts as a daemon in a session of its own, and
    pacman went on running, and pacman's lock was left behind, on which every
    later -Fy failed. Here the stand-in mirror answers nothing. While it
    waits, fakeroot, faked and pacman have to be there, and once file_lists
    has given up, none of them may be. The next run, against a mirror that
    answers, has to read its list.
    """
    mirror_dir, dbpath = os.path.join(workdir, "stall-mirror"), os.path.join(workdir, "stall-copy")
    write_file_list_database(os.path.join(mirror_dir, "core.files"), {"probe": ["usr/share/probe/one"]},
                             1_700_000_000)
    with probe_entry() as probe, StandInMirror(mirror_dir, probe) as mirror:
        mirror.mode = "stall"
        problem, _ = stand_in_file_lists(workdir, mirror, dbpath, STAND_IN_TIMEOUT)
        during, after = mirror.processes[:1], process_names(probe)
        if problem != f"pacman -Fy did not finish within {STAND_IN_TIMEOUT} s":
            out_errors.append(f"❌ file_lists against a mirror that answers nothing returned {problem!r}.")
        if not during or not {"fakeroot", "faked", "pacman"} <= set(during[0]):
            out_errors.append(f"❌ file_lists against a mirror that answers nothing: while the mirror waited, "
                              f"the run had the processes {during!r}, not fakeroot, faked and pacman.")
        if after:
            out_errors.append(f"❌ file_lists against a mirror that answers nothing left {after!r} running after "
                              f"its timeout.")
        mirror.released.set()
        mirror.mode = "serve"
        problem, listed = stand_in_file_lists(workdir, mirror, dbpath)
        if problem is not None or listed != [("probe", "usr/share/probe/one")]:
            out_errors.append(f"❌ file_lists against a mirror, after a timeout: returned {problem!r} and listed "
                              f"{listed!r}, expected None and the list of the mirror.")


def check_file_lists_stop_after_failure(workdir, out_errors):
    """No process of a run outlives a failing pacman -Fy.

    When pacman fails, fakeroot's trap sends faked a SIGTERM and exits
    without waiting for faked to end. Here the stand-in mirror answers 404,
    so pacman -Fy fails, and once file_lists has returned, nothing of the run
    may be left.
    """
    mirror_dir, dbpath = os.path.join(workdir, "missing-mirror"), os.path.join(workdir, "missing-copy")
    os.makedirs(mirror_dir)
    with probe_entry() as probe, StandInMirror(mirror_dir, probe) as mirror:
        mirror.mode = "missing"
        problem, _ = stand_in_file_lists(workdir, mirror, dbpath)
        during, after = mirror.processes[:1], process_names(probe)
        if problem is None or not problem.startswith("pacman -Fy failed ("):
            out_errors.append(f"❌ file_lists against a mirror that answers 404 returned {problem!r}.")
        if not during or not {"fakeroot", "faked", "pacman"} <= set(during[0]):
            out_errors.append(f"❌ file_lists against a mirror that answers 404: while the mirror answered, the "
                              f"run had the processes {during!r}, not fakeroot, faked and pacman.")
        if after:
            out_errors.append(f"❌ file_lists against a mirror that answers 404 left {after!r} running.")


class ReaderFailure(Exception):
    """What the reader of the listing raises in check_file_lists_stop_after_exception."""


def check_file_lists_stop_after_exception(workdir, out_errors):
    """No process of a run outlives an exception in the code that reads its output.

    A bug in the code that reads the listing raises while pacman -Fl is still
    writing it, and pacman then blocks on the full pipe for as long as
    validate-logic.py runs. Here the reader raises at the first line of a
    listing larger than a pipe holds, while pacman is still there; once the
    exception has left file_lists, nothing of the run may be left.
    """
    mirror_dir, dbpath = os.path.join(workdir, "raise-mirror"), os.path.join(workdir, "raise-copy")
    write_file_list_database(os.path.join(mirror_dir, "core.files"),
                             {"probe": [f"usr/share/probe/file-{i:05}" for i in range(5000)]}, 1_700_000_000)
    with probe_entry() as probe, StandInMirror(mirror_dir, probe) as mirror:
        during = []

        def fail(line):
            during.extend(process_names(probe))
            raise ReaderFailure(line)

        try:
            problem = file_lists(dbpath, {"core": f"Server = {mirror.url}"}, workdir, fail)
        except ReaderFailure:
            pass
        else:
            out_errors.append(f"❌ file_lists did not pass on the exception of its reader, and returned {problem!r}.")
        after = process_names(probe)
        if "pacman" not in during:
            out_errors.append(f"❌ file_lists: when its reader raised, the run had the processes {during!r}, "
                              f"without pacman.")
        if after:
            out_errors.append(f"❌ file_lists left {after!r} running after its reader raised an exception.")


def user_unit(path):
    """The name of the user unit that PATH, a path of a file list without its leading slash, installs, or None.

    A user unit is a file directly in usr/lib/systemd/user/. A drop-in in a
    .d directory or a link in a .wants directory below it belongs to a unit
    but is none itself, and pacman lists each directory as well, with a
    trailing slash.
    """
    name = path[len(USER_UNIT_DIR):] if path.startswith(USER_UNIT_DIR) else ""
    return name if name and "/" not in name else None


def check_user_unit(out_errors):
    """user_unit() takes the files directly in usr/lib/systemd/user/, and nothing else.

    The checks of the lines that stop the portals at login take the user
    units of a package from its file list. A drop-in or a .wants link
    counted as a unit would demand a line that stops something that is no
    unit, and the directory itself, which pacman lists with a trailing
    slash, a unit without a name. A file of usr/lib/systemd/user-generators/
    or of the system units is no user unit either.
    """
    expected = {
        "usr/lib/systemd/user/xdg-desktop-portal-gtk.service": "xdg-desktop-portal-gtk.service",
        "usr/lib/systemd/user/gnome-keyring-daemon.socket": "gnome-keyring-daemon.socket",
        "usr/lib/systemd/user/": None,
        "usr/lib/systemd/user/probe.service.d/": None,
        "usr/lib/systemd/user/probe.service.d/override.conf": None,
        "usr/lib/systemd/user/graphical-session.target.wants/probe.service": None,
        "usr/lib/systemd/user-generators/probe": None,
        "usr/lib/systemd/system/probe.service": None,
    }
    for path, unit in expected.items():
        if user_unit(path) != unit:
            out_errors.append(f"❌ user_unit() takes {user_unit(path)!r} from {path}; expected {unit!r}.")


def repository_matches(dbpath, repos, patterns, unit_packages, workdir):
    """What each of PATTERNS matches in REPOS, the files that localsearch installs there, and the user units of each of UNIT_PACKAGES.

    check_no_extract passes the repositories that a Ditana system installs
    from: core, extra and multilib, and the Ditana repository where its
    mirrorlist is installed. A single pacman -Fl lists every file of every
    package. pacman -Fx would
    go through all of them again for each pattern, and it compares with a
    regular expression that ignores case. Only a path that begins with the
    literal part of a pattern or with usr/lib/systemd/user/, or a file of
    localsearch, is decoded and goes on to fnmatch. A path that lacks the
    literal part of a pattern cannot match it, so letting the user units
    through changes no hit.

    Returns ({pattern: {package: first path it matches}}, [files of localsearch],
    {package: {user units}}, None), or (None, None, None, reason) where
    file_lists has no usable copy. A user unit is what user_unit() takes
    from a path, collected over all of REPOS; a package of UNIT_PACKAGES
    that installs none, or is not in REPOS, maps to an empty set.
    """
    prefixes = tuple({os.fsencode(literal_prefix(p)) for p in patterns} | {os.fsencode(USER_UNIT_DIR)})
    package_field = b"\0" + os.fsencode(LOCALSEARCH) + b"\0"
    hits = {pattern: {} for pattern in patterns}
    localsearch_files = []
    units = {package: set() for package in unit_packages}

    def entry(line):
        of_localsearch = package_field in line
        if not of_localsearch and not line.rpartition(b"\0")[2].startswith(prefixes):
            return
        _, package, _, path = os.fsdecode(line.rstrip(b"\n")).split("\0")
        if of_localsearch and not path.endswith("/"):
            localsearch_files.append(path)
        unit = user_unit(path)
        if unit is not None and package in units:
            units[package].add(unit)
        for pattern, packages in hits.items():
            if package not in packages and pacman_fnmatch(pacman_glob(pattern), path):
                packages[package] = path

    problem = file_lists(dbpath, repos, workdir, entry)
    if problem is not None:
        return None, None, None, problem
    return hits, localsearch_files, units, None


def check_localsearch_entry_points(patterns, files, out_errors):
    """Every file through which localsearch starts matches a pattern of block-localsearch.

    localsearch has to stay installed: nautilus, gnome-music and gnome-photos
    depend on it, and nautilus aborts without its GSettings schema. So only
    the files it starts from are blocked, every file the package installs
    below usr/lib/systemd/user/, usr/share/dbus-1/services/ and
    etc/xdg/autostart/. Upstream has renamed them before: tracker-miner-fs-3
    became localsearch-3 in 3.8, without an alias. A new name or a new entry
    point would let localsearch run again without anything failing.
    """
    entry_points = [path for path in files if path.startswith(LOCALSEARCH_ENTRY_DIRS)]
    if not patterns:
        out_errors.append(f"❌ Setting '{BLOCK_LOCALSEARCH}' does not call {NO_EXTRACT}.")
        return
    if not entry_points:
        out_errors.append(f"❌ {LOCALSEARCH} installs nothing below {', '.join(LOCALSEARCH_ENTRY_DIRS)} in the "
                          f"repositories, or is gone from them: '{BLOCK_LOCALSEARCH}' needs a look.")
        return
    for path in entry_points:
        if not noextract_blocks(patterns, path):
            out_errors.append(f"❌ {LOCALSEARCH} installs {path}, which no pattern of '{BLOCK_LOCALSEARCH}' "
                              f"blocks: localsearch can start through it.")


def check_localsearch_spares_other_files(patterns, files, out_errors):
    """No pattern of block-localsearch matches a file of localsearch outside the directories it starts from.

    localsearch stays installed because nautilus aborts without its GSettings
    schema, usr/share/glib-2.0/schemas/org.freedesktop.Tracker3.Miner.Files.gschema.xml.
    A pattern that reaches beyond usr/lib/systemd/user/,
    usr/share/dbus-1/services/ and etc/xdg/autostart/ can block it:
    usr/share/*org.freedesktop.Tracker3.Miner* would, and the other checks
    would pass all the same, since that pattern still covers the entry points
    it was written for and matches files of localsearch alone. An exception
    blocks nothing and is left out.
    """
    for pattern in patterns:
        if pattern.startswith("!"):
            continue
        for path in files:
            if not path.startswith(LOCALSEARCH_ENTRY_DIRS) and pacman_fnmatch(pacman_glob(pattern), path):
                out_errors.append(f"❌ NoExtract pattern '{pattern}' of '{BLOCK_LOCALSEARCH}' matches {path} of "
                                  f"{LOCALSEARCH}, outside the directories it starts from: it blocks more than "
                                  f"its entry points.")


def package_dependencies(dbpath, repos, names):
    """The dependencies by name of the packages NAMES in REPOS, as the private copy of the file lists at DBPATH holds them.

    The file list of a repository holds the desc of every package beside its
    files, with %NAME% and %DEPENDS%, so the dependencies come without the
    package databases of -Sy. A version constraint is dropped: nautilus>=40
    counts as nautilus. A package in several repositories counts as it is in
    the first of REPOS, the one pacman installs it from. Returns {name:
    [dependencies]} for the packages it finds.
    """
    found = {}
    for repo in repos:
        with tarfile.open(os.path.join(dbpath, "sync", f"{repo}.files"), "r|*") as archive:
            for member in archive:
                directory, _, base = member.name.partition("/")
                if base != "desc" or directory.rsplit("-", 2)[0] not in names:
                    continue
                fields, key = {}, None
                for line in archive.extractfile(member).read().decode().splitlines():
                    if re.fullmatch(r"%[A-Z0-9]+%", line):
                        key = line
                        fields[key] = []
                    elif line and key is not None:
                        fields[key].append(line)
                    else:
                        key = None
                name = fields.get("%NAME%", [None])[0]
                if name in names and name not in found:
                    found[name] = [re.split(r"[<>=]", dep, maxsplit=1)[0] for dep in fields.get("%DEPENDS%", [])]
    return found


def check_package_dependencies(workdir, out_errors):
    """package_dependencies() reads %DEPENDS% alone, drops version constraints, and takes a package from the first repository that holds it.

    A desc lists %OPTDEPENDS%, %MAKEDEPENDS% and %CHECKDEPENDS% beside
    %DEPENDS%, and a name taken from one of them would let
    check_nautilus_dependencies pass for a package that installs without
    it. The stand-in repositories hold a package with a version constraint
    on one dependency and its other dependencies beside, and a package that
    both repositories hold, with different dependencies.
    """
    dbpath = os.path.join(workdir, "dependencies")
    write_file_list_database(os.path.join(dbpath, "sync", "first.files"), {"probe": [], "twice": []}, 1_700_000_000,
                             {"probe": "%DEPENDS%\nnautilus>=40\nglib2\n\n%OPTDEPENDS%\nlocalsearch: search\n\n"
                                       "%MAKEDEPENDS%\nmeson\n\n%CHECKDEPENDS%\npython\n\n",
                              "twice": "%DEPENDS%\nfirst\n\n"})
    write_file_list_database(os.path.join(dbpath, "sync", "second.files"), {"twice": [], "other": []},
                             1_700_000_000, {"twice": "%DEPENDS%\nsecond\n\n", "other": "%DEPENDS%\nnautilus\n\n"})
    expected = {"probe": ["nautilus", "glib2"], "twice": ["first"]}
    got = package_dependencies(dbpath, ("first", "second"), {"probe", "twice", "missing"})
    if got != expected:
        out_errors.append(f"❌ package_dependencies() read {got!r} from the stand-in repositories; expected "
                          f"{expected!r}.")


def check_nautilus_dependencies(depends, out_errors):
    """xdg-desktop-portal-gnome still depends on nautilus, and nautilus on localsearch, in the current repositories.

    install-niri installs xdg-desktop-portal-gnome for ScreenCast and
    Screenshot, and nautilus comes with it. That is why install-niri keeps
    pacman from extracting the D-Bus service of nautilus for
    org.freedesktop.FileManager1 and its launcher. nautilus in turn brings
    localsearch, which block-localsearch keeps installed but never lets
    run, since nautilus aborts without its GSettings schema. Should one of
    these dependencies go, the patterns that rest on it block files of a
    package that no longer arrives for the reason they give, and they need
    a second look. DEPENDS is what package_dependencies() returns.
    """
    for package, dependency, setting in NAUTILUS_DEPENDENCIES:
        if package not in depends:
            out_errors.append(f"❌ {package} is not in the repositories, and the NoExtract patterns of '{setting}' rest "
                              f"on its dependency on {dependency}: they need a second look.")
        elif dependency not in depends[package]:
            out_errors.append(f"❌ {package} no longer depends on {dependency} in the repositories, and the NoExtract "
                              f"patterns of '{setting}' rest on that dependency: they need a second look.")


def check_no_extract_patterns_one_package(calls, hits, out_errors):
    """Every NoExtract pattern a setting enters matches files of exactly one package in the current repositories.

    A pattern that matches nothing is dead: the file it was written for has
    been renamed or dropped, and it blocks nothing any more. One that matches
    files of several packages blocks something it was not meant for:
    usr/lib/localsearch-* would also have taken localsearch-testutils apart.
    """
    for name, _, patterns in calls:
        for pattern in patterns:
            packages = hits[pattern]
            if not packages:
                out_errors.append(f"❌ NoExtract pattern '{pattern}' of '{name}' matches no file in the "
                                  f"repositories: it blocks nothing.")
            elif len(packages) > 1:
                listing = ", ".join(f"{package} ({path})" for package, path in sorted(packages.items()))
                out_errors.append(f"❌ NoExtract pattern '{pattern}' of '{name}' matches files of "
                                  f"{len(packages)} packages, {listing}: it blocks more than it is meant to.")


def check_window_buttons_package(hits, out_errors):
    """The package of the window buttons installs the module where niri.jsonc has waybar load it from.

    waybar writes an error to its log where the file is missing and goes on
    without the module, so that niri would have a bar without a taskbar.
    HITS is what repository_matches() found, the path of the module among its
    patterns. The package is in the Ditana repository alone.
    """
    path = WINDOW_BUTTONS_OPTIONS['module_path'].lstrip('/')
    if WINDOW_BUTTONS_PACKAGE not in hits[path]:
        out_errors.append(f"❌ The package {WINDOW_BUTTONS_PACKAGE} in the Ditana repository does not install /{path}, "
                          f"from where {WAYBAR_NIRI_CONFIG} has waybar load the window buttons.")


# The configuration of Wayfire in the skeleton, the setting that ships it and
# installs Wayfire, and the directory into which the packages put Wayfire's
# plugins.
WAYFIRE_INI = '/etc/skel/.config/wayfire.ini'
WAYFIRE_SETTING = 'install-wayfire'
WAYFIRE_PLUGIN_DIR = '/usr/lib/wayfire'


def wayfire_ini_value(text, section, option):
    """The value of OPTION in SECTION of TEXT, the content of a wayfire.ini, as Wayfire reads it, or None where TEXT sets none.

    This follows load_configuration_options_from_string in src/file.cpp of
    wf-config: a line ends at the first # that no backslash precedes, and \\#
    stands for #; a line that then ends in a backslash which no other
    backslash escapes goes on in the next line, without that backslash; a
    line [NAME] opens the section NAME, the same one again where it repeats,
    and an option line splits at its first =. A later value replaces an
    earlier one.
    """
    lines, joining = [], False
    for raw in text.split('\n'):
        comment = re.search(r'(?<!\\)#', raw)
        line = (raw if comment is None else raw[:comment.start()]).replace('\\#', '#').rstrip()
        if joining:
            lines[-1] += line
        else:
            lines.append(line)
        joining = lines[-1].endswith('\\')
        if joining:
            lines[-1] = lines[-1][:-1]
            joining = not lines[-1].endswith('\\')
    value, current = None, None
    for line in map(str.strip, lines):
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1]
        elif current == section and '=' in line:
            name, _, rest = line.partition('=')
            if name.strip() == option:
                value = rest.strip()
    return value


def wayfire_plugins(text):
    """The plugins that [core] plugins names in TEXT, the content of a wayfire.ini, in their order.

    Wayfire splits the value at whitespace (reload_dynamic_plugins in
    src/core/plugin-loader.cpp).
    """
    return (wayfire_ini_value(text, 'core', 'plugins') or '').split()


def wayfire_plugin_path(plugin):
    """The file from which Wayfire loads PLUGIN, a name from [core] plugins, on a Ditana system.

    A name that begins with / is the path itself, and any other one stands
    for libNAME.so in WAYFIRE_PLUGIN_DIR (get_plugin_path_for_name in
    src/core/plugin-loader.cpp of Wayfire). Wayfire looks first in the
    directories that WAYFIRE_PLUGIN_PATH names and in three below
    ~/.local/share/wayfire/, but Ditana sets no such variable and ships
    nothing there.
    """
    return plugin if plugin.startswith('/') else f'{WAYFIRE_PLUGIN_DIR}/lib{plugin}.so'


def check_wayfire_ini_reading(out_errors):
    """What wayfire_plugins() makes of the forms that the plugins line of a wayfire.ini can take.

    The check of the packages behind Wayfire's plugins sees the line only
    through it. Without the continuation after a backslash, the plugins on
    the lines that follow would go unchecked; a comment at the end of the
    line would count as plugins of its own. A backslash inside a comment
    continues nothing, since wf-config removes the comments before it joins
    lines, and one that another backslash escapes stays in the value.
    """
    expected = {
        "[core]\nplugins = ipc grid\n": ["ipc", "grid"],
        "[core]\nplugins = ipc \\\n    grid \\\n    wrot\n": ["ipc", "grid", "wrot"],
        "[core]\nplugins = ipc # grid\n": ["ipc"],
        "[core]\nplugins = ipc\\#grid\n": ["ipc#grid"],
        "[core]\nplugins = ipc # grid \\\nwrot\n": ["ipc"],
        "[core]\nplugins = ipc \\\\\nwrot\n": ["ipc", "\\"],
        "  [core]  \n  plugins=ipc\nplugins_more = grid\n": ["ipc"],
        "[core]\nplugins = ipc\n[move]\nplugins = grid\n": ["ipc"],
        "[core]\nplugins = ipc\n[move]\n[core]\nplugins = grid\n": ["grid"],
        "plugins = ipc\n[core]\nxwayland = true\n": [],
    }
    for text, plugins in expected.items():
        if wayfire_plugins(text) != plugins:
            out_errors.append(f"❌ wayfire_plugins() reads {wayfire_plugins(text)!r} from {text!r}; expected "
                              f"{plugins!r}.")


def check_wayfire_plugin_packages(all_settings, plugins, hits, out_errors):
    """Every plugin that wayfire.ini loads comes from a package that install-wayfire installs.

    Wayfire leaves out a plugin that it cannot load, writes why to its log
    and starts all the same, so nothing on screen shows that a key binding or
    an effect is gone. This sees only whether a package installs the file of
    a plugin, not whether that file was built for the Wayfire beside it. It
    would have stayed silent about wayfire-plugins-extra in the Ditana
    repository, built for Wayfire 0.10 and listed in install-wayfire:
    Wayfire 0.11 could not even load any of the six of its plugins that
    wayfire.ini named, since each needs a symbol that Wayfire 0.11 no longer
    has, and dlopen reports it as an "undefined symbol". The plugins have
    since left wayfire.ini, and the package install-wayfire. One of them back
    in the line without its package, or a package that leaves install-wayfire
    while its plugins stay, would not be sure to be installed with Wayfire.
    Only the packages that install-wayfire names count, not those they bring
    along as dependencies, which any update of theirs can drop. PLUGINS are
    the names in [core] plugins, and HITS is what repository_matches() found,
    the file of each plugin among its patterns. install-wayfire installs
    packages from the Ditana repository as well, so this runs only where the
    file lists hold it.
    """
    installed = set(named_setting(all_settings, WAYFIRE_SETTING).get('arch-packages', []))
    for plugin in plugins:
        path = wayfire_plugin_path(plugin)
        packages = sorted(hits[path.lstrip('/')])
        if not packages:
            out_errors.append(f"❌ {WAYFIRE_INI} loads the plugin {plugin}, but no package in the repositories "
                              f"installs {path}: Wayfire starts without it.")
        elif installed.isdisjoint(packages):
            out_errors.append(f"❌ {WAYFIRE_INI} loads the plugin {plugin}, which only {' and '.join(packages)} "
                              f"install{'s' if len(packages) == 1 else ''}, at {path}, and '{WAYFIRE_SETTING}' does "
                              f"not list {'it' if len(packages) == 1 else 'any of them'} in its arch-packages.")


def check_no_extract(all_settings, out_errors):
    """Runs the checks of the NoExtract patterns and of the private copy of the file lists they are compared with.

    The checks of the package of the window buttons and of the packages of
    Wayfire's plugins come along, since they read the same file lists.

    Returns the user units that the file lists in the repositories hold for
    each package of USER_UNIT_PACKAGES, as repository_matches() finds them,
    for the checks of the lines that stop the portals and the notification
    daemons at login; None where the file lists are skipped or fail.
    """
    calls = no_extract_calls(all_settings, out_errors)
    check_no_extract_shipped(all_settings, calls, out_errors)
    check_package_databases_path(out_errors)
    check_wayfire_ini_reading(out_errors)
    with open(repo_path(WAYFIRE_INI)) as f:
        plugins = wayfire_plugins(f.read())
    with tempfile.TemporaryDirectory() as workdir:
        check_no_extract_helper(calls, workdir, out_errors)
        check_package_dependencies(workdir, out_errors)
        check_user_unit(out_errors)
        missing = [tool for tool in ("pacman", "fakeroot") if shutil.which(tool) is None]
        if missing:
            skip("pacman-fakeroot", f"No {' and no '.join(missing)} here: skipping the checks of the private copy of "
                 f"the file lists, and of the NoExtract patterns, the dependencies they rest on, the user units of the "
                 f"portals, of nautilus and of the notification daemons, the package of the window buttons and the "
                 f"packages of Wayfire's plugins against the repositories.", out_errors)
            return None
        check_file_lists_keep_copy(workdir, out_errors)
        check_file_lists_unreadable(workdir, out_errors)
        check_file_lists_stop_after_timeout(workdir, out_errors)
        check_file_lists_stop_after_failure(workdir, out_errors)
        check_file_lists_stop_after_exception(workdir, out_errors)
        repos = {repo: f"Include = {ARCH_MIRRORLIST}" for repo in ("core", "extra", "multilib")}
        if os.path.isfile(DITANA_MIRRORLIST):
            repos["ditana"] = f"Include = {DITANA_MIRRORLIST}"
        else:
            skip("ditana-mirrorlist", f"No {DITANA_MIRRORLIST} here: comparing the NoExtract patterns with the Arch "
                 f"repositories only, and skipping the checks of the package of the window buttons and of the "
                 f"packages of Wayfire's plugins.", out_errors)
        patterns = list(dict.fromkeys(p for _, _, ps in calls for p in ps))
        patterns.append(WINDOW_BUTTONS_OPTIONS['module_path'].lstrip('/'))
        patterns.extend(wayfire_plugin_path(plugin).lstrip('/') for plugin in plugins)
        try:
            hits, files, units, problem = repository_matches(package_databases_path(), repos, patterns,
                                                             USER_UNIT_PACKAGES, workdir)
        except RuntimeError as e:
            out_errors.append(f"❌ {e}")
            return None
        if problem is not None:
            skip("file-lists", f"{problem}: skipping the checks of the NoExtract patterns, the dependencies they rest "
                 f"on, the user units of the portals, of nautilus and of the notification daemons, the package of the "
                 f"window buttons and the packages of Wayfire's plugins against the repositories.", out_errors)
            return None
        own = [p for name, _, ps in calls if name == BLOCK_LOCALSEARCH for p in ps]
        check_localsearch_entry_points(own, files, out_errors)
        check_localsearch_spares_other_files(own, files, out_errors)
        check_no_extract_patterns_one_package(calls, hits, out_errors)
        if "ditana" in repos:
            check_window_buttons_package(hits, out_errors)
            check_wayfire_plugin_packages(all_settings, plugins, hits, out_errors)
        try:
            depends = package_dependencies(package_databases_path(), repos,
                                           {package for package, _, _ in NAUTILUS_DEPENDENCIES})
        except (OSError, tarfile.TarError) as e:
            out_errors.append(f"❌ The private copy of the file lists yields no dependencies: {e}")
        else:
            check_nautilus_dependencies(depends, out_errors)
    return units


print("🔍 Checking the NoExtract patterns that settings enter...")
no_extract_errors = []
user_units = check_no_extract(settings, no_extract_errors)
for line in no_extract_errors:
    print(line)
if no_extract_errors:
    errors = True

# ---------------------------------------------------------------------------
# Where xdg-desktop-portal routes each interface under niri, COSMIC, XFCE, and
# Wayfire.
#
# niri gets ScreenCast and Screenshot exclusively from
# xdg-desktop-portal-gnome, and install-niri installs it. The
# niri-portals.conf that Ditana ships in /etc/xdg/xdg-desktop-portal/ hands
# FileChooser to xdg-desktop-portal-gtk, and xdg-desktop-portal reads this
# configuration on top of niri's own file located in
# /usr/share/xdg-desktop-portal/. The wayfire-portals.conf that Ditana
# provides alongside it hands the interfaces under Wayfire to wlr, gtk, and
# gnome-keyring, or to no portal at all, whereas the * in Wayfire's own file
# would hand them to cosmic and gnome; only Settings continues to reach cosmic
# and gnome as well, following gtk. The checks start the real xdg-desktop-portal
# with the portals installed here and read where it routes each interface.
# ---------------------------------------------------------------------------

XDG_DESKTOP_PORTAL = '/usr/lib/xdg-desktop-portal'
PORTAL_CONFIG_DIR = '/etc/xdg/xdg-desktop-portal'
PORTAL_DATA_DIR = '/usr/share/xdg-desktop-portal'
IMPL_PORTAL = 'org.freedesktop.impl.portal.'

# The files that the checks take from the packages installed here, each one
# associated with the package responsible for installing it. niri-git
# installs niri-portals.conf as well.
PORTAL_PREREQUISITES = (
    (XDG_DESKTOP_PORTAL, 'xdg-desktop-portal'),
    (f'{PORTAL_DATA_DIR}/portals/gnome.portal', 'xdg-desktop-portal-gnome'),
    (f'{PORTAL_DATA_DIR}/portals/gtk.portal', 'xdg-desktop-portal-gtk'),
    (f'{PORTAL_DATA_DIR}/portals/cosmic.portal', 'xdg-desktop-portal-cosmic'),
    (f'{PORTAL_DATA_DIR}/portals/wlr.portal', 'xdg-desktop-portal-wlr'),
    (f'{PORTAL_DATA_DIR}/portals/gnome-keyring.portal', 'gnome-keyring'),
    (f'{PORTAL_DATA_DIR}/niri-portals.conf', 'niri'),
    (f'{PORTAL_DATA_DIR}/cosmic-portals.conf', 'xdg-desktop-portal-cosmic'),
    (f'{PORTAL_DATA_DIR}/xfce-portals.conf', 'xfce4-session'),
    (f'{PORTAL_DATA_DIR}/wayfire-portals.conf', 'wayfire'),
)

# The packages installed by install-niri for screen sharing, and the
# nautilus files that install-niri prevents pacman from extracting. The
# routing checks take the portal packages from this machine rather than from
# install-niri, so they would not notice if one of these were removed from
# niri.kdl.
NIRI_PORTAL_PACKAGES = ('xdg-desktop-portal-gnome', 'wireplumber')
NAUTILUS_NO_EXTRACT = ('usr/share/dbus-1/services/org.freedesktop.FileManager1.service',
                       'usr/share/applications/org.gnome.Nautilus.desktop')

# The portal packages that Ditana's wayfire-portals.conf assigns interfaces to,
# each with the setting that installs it, and the file itself, which
# install-wayfire ships. The routing checks take the portal packages from this
# machine and the file from folders/, so they would not notice if one of these
# left its setting.
WAYFIRE_PORTAL_PACKAGES = (('install-wayfire', 'xdg-desktop-portal-wlr'),
                           ('install-niri-or-wayfire', 'xdg-desktop-portal-gtk'),
                           ('install-desktop-environment', 'gnome-keyring'))
WAYFIRE_PORTAL_CONF = f'{PORTAL_CONFIG_DIR}/wayfire-portals.conf'

# The value of XDG_CURRENT_DESKTOP in a Wayfire session, as specified
# by the DesktopNames in Wayfire's own wayfire.desktop file.
WAYFIRE = 'Wayfire:wlroots'

# Where the sessions of niri, COSMIC, XFCE, and Wayfire, named by their
# XDG_CURRENT_DESKTOP, must route these interfaces. None signifies the
# complete absence of a portal. Within Wayfire, these are the interfaces
# whose portal is not determined by the default in Ditana's
# wayfire-portals.conf; check_portals_wayfire derives every other one from
# the .portal files of WAYFIRE_DEFAULT.
PORTAL_ROUTES = {
    'niri': {'ScreenCast': 'gnome', 'Screenshot': 'gnome', 'FileChooser': 'gtk'},
    'COSMIC': {'ScreenCast': 'cosmic', 'Screenshot': 'cosmic'},
    'XFCE': {'FileChooser': 'gtk'},
    WAYFIRE: {'Secret': 'gnome-keyring', 'Inhibit': None},
}

# The portals that the default in Ditana's wayfire-portals.conf names, in the
# sequence they appear. The interfaces each one implements are determined by
# reading its .portal file, the one that xdg-desktop-portal reads.
WAYFIRE_DEFAULT = ('wlr', 'gtk')

# The run under niri lacking Ditana's files, in addition to one for each desktop
# listed in PORTAL_ROUTES.
NIRI_WITHOUT_DITANA = "niri without Ditana's files"

PORTAL_TIMEOUT = 30

# The line through which xdg-desktop-portal -v declares it holds its bus name.
# It has already routed every interface by that point.
PORTAL_READY = 'org.freedesktop.portal.Desktop acquired'
PORTAL_ROUTE_RE = re.compile(r'\b(?:Using|Choosing) ([\w.-]+)\.portal for ([\w.]+)')

# A session bus capable of launching no service: it names no directory for
# service files. The policy adheres to that of dbus's session.conf.
PRIVATE_BUS_CONFIG = """\
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


class PortalReady(Exception):
    """Raised by the reader of a run of xdg-desktop-portal at PORTAL_READY, so that run_contained ends the run."""


def portal_run_paths(run):
    """The socket of the private bus and the runtime directory of a run of xdg-desktop-portal in the directory RUN."""
    return os.path.join(run, "bus"), os.path.join(run, "runtime")


def portal_routes(desktop, config_dirs, workdir):
    """Where the real xdg-desktop-portal routes each interface under DESKTOP, as {interface: [portal, ...]}.

    dbus-run-session starts it on a private bus that names no directory of
    service files, so that no backend can start, and the system bus points
    there as well. The environment is built from scratch, with a home and a
    runtime directory of its own: nothing of the session that runs the
    checks gets in, neither its bus nor its PipeWire nor its
    ~/.config/xdg-desktop-portal. XDG_CURRENT_DESKTOP is DESKTOP,
    XDG_CONFIG_DIRS is CONFIG_DIRS, and XDG_DATA_DIRS is /usr/share, so
    that the files of the packages in /usr/share/xdg-desktop-portal/ count
    as on an installed system. Unset, XDG_DATA_DIRS would add
    /usr/local/share/xdg-desktop-portal/, and with it whatever this machine
    keeps there. xdg-desktop-portal also reads /etc/xdg-desktop-portal/, a
    path built into it, whatever XDG_CONFIG_DIRS says, so a portals.conf or
    a *-portals.conf of this machine there can still change the result.
    XDG_DESKTOP_PORTAL_DIR would name the files directly, but
    xdg-desktop-portal then ignores every other directory and with it the
    layering of the configuration files, so that it routes differently from
    an installed system.

    The lines "Using X.portal for Y" of -v say where each interface goes,
    and "Choosing X.portal for Y as a last-resort fallback" where no
    configuration names a portal for it; Settings takes several portals.
    xdg-desktop-portal routes every interface before it acquires its bus
    name, and the run ends at the line that says so. Neither
    xdg-desktop-portal nor the bus ends on its own, and dbus-run-session
    leaves both running when it is stopped itself, so run_contained stops
    them.

    Returns (routes, None, RUN), or (None, why, RUN) where xdg-desktop-portal
    did not get that far. RUN is the directory of the run below WORKDIR.
    """
    run = tempfile.mkdtemp(prefix="p", dir=workdir)
    socket_path, runtime = portal_run_paths(run)
    bus_config = os.path.join(run, "bus.conf")
    write_file(bus_config, PRIVATE_BUS_CONFIG.format(socket=socket_path))
    home = os.path.join(run, "home")
    os.mkdir(home)
    os.mkdir(runtime, 0o700)
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": home,
        "XDG_RUNTIME_DIR": runtime,
        "XDG_CONFIG_DIRS": config_dirs,
        "XDG_DATA_DIRS": os.path.dirname(PORTAL_DATA_DIR),
        "XDG_CURRENT_DESKTOP": desktop,
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={socket_path}",
    }
    routes, lines = {}, []

    def entry(raw):
        line = raw.decode(errors="replace").rstrip("\n")
        lines.append(line)
        match = PORTAL_ROUTE_RE.search(line)
        if match:
            portals = routes.setdefault(match[2], [])
            if match[1] not in portals:
                portals.append(match[1])
        elif PORTAL_READY in line:
            raise PortalReady

    argv = ["dbus-run-session", f"--config-file={bus_config}", "--", XDG_DESKTOP_PORTAL, "-v"]
    try:
        status = run_contained(argv, PORTAL_TIMEOUT, None, entry, env)
    except PortalReady:
        return routes, None, run
    last = lines[-1] if lines else "no output"
    if status is None:
        return None, f"it did not acquire its bus name within {PORTAL_TIMEOUT} s (last line: {last!r})", run
    return None, f"it ended with exit status {status} before it acquired its bus name (last line: {last!r})", run


def portal_list(portals):
    """PORTALS as a message names them: 'gnome', 'cosmic, gtk', or 'no portal'."""
    return ", ".join(portals) if portals else "no portal"


def portal_interfaces(path):
    """The interfaces, by their full names, that the .portal file at PATH lists under Interfaces in its [portal] group.

    xdg-desktop-portal reads the file as a GKeyFile, in which the key is
    case-sensitive and = alone separates it from its value, and splits the
    list at each semicolon; the one at its end leaves no name.
    """
    parser = configparser.ConfigParser(delimiters=('=',), interpolation=None, strict=False)
    parser.optionxform = str
    parser.read(path, encoding="utf-8")
    return {name.strip() for name in parser.get('portal', 'Interfaces', fallback='').split(';') if name.strip()}


def expect_portal_routes(desktop, routes, expected, out_errors):
    """Reports each interface of EXPECTED, by its short name, that ROUTES does not send to the one portal given there."""
    for interface, portal in expected.items():
        portals = routes.get(IMPL_PORTAL + interface, [])
        if portals != [portal]:
            out_errors.append(f"❌ Under {desktop}, xdg-desktop-portal routes {IMPL_PORTAL}{interface} to "
                              f"{portal_list(portals)}; expected {portal}.")


def check_portals_niri(routes, out_errors):
    """Under niri, ScreenCast and Screenshot go to gnome, and FileChooser goes to gtk.

    niri gets ScreenCast and Screenshot from xdg-desktop-portal-gnome alone.
    Without it, browsers for Meet, Teams or Jitsi, OBS and every other
    program found neither portal, and sharing the screen failed. That
    backend delegates its file chooser to nautilus, which is not the file
    manager chosen in the installer, so Ditana's niri-portals.conf hands
    FileChooser to xdg-desktop-portal-gtk. The file names nothing else and
    relies on xdg-desktop-portal reading it on top of niri's own: read in
    its place, as with XDG_DESKTOP_PORTAL_DIR, it leaves ScreenCast and
    Screenshot with no portal at all. ROUTES maps each run to what
    portal_routes() found.
    """
    expect_portal_routes('niri', routes['niri'], PORTAL_ROUTES['niri'], out_errors)


def check_portals_niri_file_chooser_only(routes, out_errors):
    """Under niri, Ditana's files move FileChooser alone: every other interface goes where niri's own file sends it.

    niri-portals.conf names FileChooser and nothing else, since
    xdg-desktop-portal reads it on top of niri's own file, and README.md
    says that every other interface stays as niri sets it. The run without
    Ditana's files is the yardstick.
    """
    ditana, plain = routes['niri'], routes[NIRI_WITHOUT_DITANA]
    for interface in sorted(ditana.keys() | plain.keys()):
        if interface != IMPL_PORTAL + 'FileChooser' and ditana.get(interface, []) != plain.get(interface, []):
            out_errors.append(f"❌ Under niri, Ditana's files move {interface} from "
                              f"{portal_list(plain.get(interface, []))} to {portal_list(ditana.get(interface, []))}; "
                              f"they are to move FileChooser alone.")


def check_portals_without_gnome(routes, out_errors):
    """gnome.portal changes nothing under COSMIC and XFCE: ScreenCast and Screenshot go to cosmic under COSMIC, FileChooser goes to gtk under XFCE, and no interface goes to gnome under either.

    install-niri installs xdg-desktop-portal-gnome for the whole system, and
    a system may hold COSMIC and XFCE beside niri. For each interface,
    xdg-desktop-portal takes the first portal of the list in the
    configuration that is installed and implements it, and for Settings
    each such portal, so a portal that gets no interface changes nothing.
    """
    for desktop in ('COSMIC', 'XFCE'):
        expect_portal_routes(desktop, routes[desktop], PORTAL_ROUTES[desktop], out_errors)
        for interface, portals in sorted(routes[desktop].items()):
            if 'gnome' in portals:
                out_errors.append(f"❌ Under {desktop}, xdg-desktop-portal routes {interface} to "
                                  f"{portal_list(portals)}: gnome.portal, which comes with niri, is to change "
                                  f"nothing there.")


def check_portals_wayfire(routes, implemented, out_errors):
    """Under Wayfire, each interface that wlr.portal lists goes to wlr, Secret to gnome-keyring, each other interface that gtk.portal lists to gtk, and Inhibit and every remaining interface to no portal; for Settings, only the first portal counts.

    Wayfire's own wayfire-portals.conf says default=wlr;*, and the * takes,
    for each interface wlr does not implement, the alphabetically first
    installed portal that does. With COSMIC installed, as it is by default,
    FileChooser went to cosmic, and xdg-desktop-portal-cosmic crashes under
    Wayfire as soon as it starts: it requires ext_foreign_toplevel_list_v1,
    which Wayfire offers only with its ext-toplevel plugin. Qt and Flatpak
    file dialogs did not appear at all. With xdg-desktop-portal-gnome, which
    install-niri installs, Notification and many more went to gnome, whose
    Notification reports success outside GNOME Shell and drops the
    notification. Ditana's wayfire-portals.conf, which xdg-desktop-portal
    reads on top of Wayfire's own, says default=wlr;gtk; and
    Secret=gnome-keyring;. Its default outranks the lines of Wayfire's own
    file, so it repeats Inhibit=none, and what it leaves open falls through
    to the * there, so it sets every other interface that neither wlr nor
    gtk implements to none. gnome implements every one of these, so a none
    that goes missing hands its interface to gnome or cosmic, which this
    check reports.

    Which interfaces wlr and gtk implement comes from their .portal files
    rather than from a list here. A later xdg-desktop-portal-gtk that
    implements an interface the file sets to none leaves that interface
    with no portal, and a later xdg-desktop-portal that brings an interface
    neither implements hands it to the * unless the file sets it to none;
    both show here as a route the check does not expect. Settings alone
    collects the portals of every file, even of one that names Settings, so
    every other installed portal that implements it follows gtk there:
    cosmic and gnome on Ditana, and kde, too, where xdg-desktop-portal-kde
    is installed. Settings asks each of them in turn, and one that crashes
    drops out, so only the first counts. ROUTES maps each run to what
    portal_routes() found, and IMPLEMENTED each portal of WAYFIRE_DEFAULT to
    the interfaces its .portal file lists.
    """
    wayfire = routes[WAYFIRE]
    named = {IMPL_PORTAL + interface: portal for interface, portal in PORTAL_ROUTES[WAYFIRE].items()}
    for interface in sorted(wayfire.keys() | named.keys() | set().union(*implemented.values())):
        listed_by = [portal for portal in WAYFIRE_DEFAULT if interface in implemented[portal]]
        if interface in named:
            portal, why = named[interface], ""
        elif listed_by:
            portal, why = listed_by[0], f", as {listed_by[0]}.portal lists it"
        else:
            portal, why = None, (f", as neither {' nor '.join(f'{p}.portal' for p in WAYFIRE_DEFAULT)} lists it, "
                                 f"through a line {interface}=none in Ditana's wayfire-portals.conf")
        expected = [] if portal is None else [portal]
        portals = wayfire.get(interface, [])
        settings = interface == IMPL_PORTAL + 'Settings'
        if (portals[:1] if settings else portals) != expected:
            out_errors.append(f"❌ Under {WAYFIRE}, xdg-desktop-portal routes {interface} to {portal_list(portals)}; "
                              f"expected {portal_list(expected)}{' first' if settings and expected else ''}{why}.")


def check_portal_runs_leave_nothing(runs, out_errors):
    """No process of a run of xdg-desktop-portal outlives it: none carries its runtime directory, and its bus takes no connection.

    Neither xdg-desktop-portal nor the private bus ends on its own, and
    dbus-run-session leaves both running when it is stopped itself. A run
    that left them behind would add a bus and a portal to the machine of
    whoever runs the checks, with every run. run_contained stops each
    process that carries its marker; this check finds them by another entry
    of their environment, and the bus by its socket. RUNS holds the
    directories of the runs.
    """
    for run in runs:
        socket_path, runtime = portal_run_paths(run)
        pids = environment_pids(f"XDG_RUNTIME_DIR={runtime}".encode())
        if pids:
            out_errors.append(f"❌ Processes {pids} of a run of xdg-desktop-portal are still there after it.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            try:
                client.connect(socket_path)
                connected = True
            except OSError:
                connected = False
        if connected:
            out_errors.append("❌ The private bus of a run of xdg-desktop-portal still takes connections after it.")


def check_niri_portal_setting(all_settings, out_errors):
    """install-niri still installs xdg-desktop-portal-gnome and wireplumber, and calls the NoExtract helper for the D-Bus service of nautilus for org.freedesktop.FileManager1 and for its launcher.

    The routing checks run xdg-desktop-portal with the portal packages
    installed on the machine, which the workflows install by hand, not with
    those of install-niri, so they stay green when one of these leaves
    niri.kdl. Without xdg-desktop-portal-gnome, niri has no portal for
    ScreenCast and Screenshot, and without wireplumber, ScreenCast finds no
    PipeWire session where install-audio is deselected. Without the call,
    nautilus, which comes with xdg-desktop-portal-gnome, takes over "Show in
    folder" and appears in the menus as a second file manager. The patterns
    are those that no_extract_calls() finds; what it has to say about other
    lines is for check_no_extract() to report. This check needs nothing of
    the machine and never skips.
    """
    setting = next((s for s in all_settings if s.get('name') == 'install-niri'), {})
    for package in NIRI_PORTAL_PACKAGES:
        if package not in setting.get('arch-packages', []):
            out_errors.append(f"❌ 'install-niri' no longer installs {package}, which screen sharing under niri rests "
                              f"on; the routing checks take the portal packages from this machine and do not notice.")
    patterns = {pattern for _, _, listed in no_extract_calls([setting], []) for pattern in listed}
    for path in NAUTILUS_NO_EXTRACT:
        if path not in patterns:
            out_errors.append(f"❌ 'install-niri' no longer calls {NO_EXTRACT} for {path}, a file of nautilus, "
                              f"which comes with xdg-desktop-portal-gnome.")


def check_wayfire_portal_settings(all_settings, out_errors):
    """install-wayfire still installs xdg-desktop-portal-wlr and ships wayfire-portals.conf, install-niri-or-wayfire still installs xdg-desktop-portal-gtk, and install-desktop-environment still installs gnome-keyring.

    Ditana's wayfire-portals.conf hands ScreenCast and Screenshot to wlr,
    Secret to gnome-keyring and most other interfaces to gtk. The routing
    checks run xdg-desktop-portal with the portal packages installed on the
    machine, which the workflows install by hand, not with those of the
    settings, and with the file as folders/ holds it, whichever setting
    ships it, so they stay green when one of these leaves its setting. An
    interface whose portal is missing falls through to the * of Wayfire's
    own file: ScreenCast, FileChooser and the others to cosmic or gnome,
    which the file exists to avoid, and Secret to whatever other Secret
    portal is installed, if any. Shipped by another setting, the file would
    be missing where that setting is not selected. This check needs nothing
    of the machine and never skips.
    """
    by_name = {setting.get('name'): setting for setting in all_settings}
    for name, package in WAYFIRE_PORTAL_PACKAGES:
        if package not in by_name.get(name, {}).get('arch-packages', []):
            out_errors.append(f"❌ '{name}' no longer installs {package}, which the portals under Wayfire rest on; "
                              f"the routing checks take the portal packages from this machine and do not notice.")
    if WAYFIRE_PORTAL_CONF not in by_name.get('install-wayfire', {}).get('files', []):
        out_errors.append(f"❌ 'install-wayfire' no longer ships {WAYFIRE_PORTAL_CONF}; the routing checks take it "
                          f"from folders/, whichever setting ships it, and do not notice.")


def check_portals(out_errors):
    """Runs xdg-desktop-portal under niri, COSMIC, XFCE and Wayfire, and under niri without Ditana's files, and checks where it routes each interface.

    Ditana's files are copied from folders/ into a directory of their own,
    which XDG_CONFIG_DIRS names, as the installer copies them into
    /etc/xdg. The checks skip where dbus-run-session, a portal package or
    one of the configuration files of niri, COSMIC, XFCE and Wayfire is
    missing.
    """
    missing = [f"{path} ({package})" for path, package in PORTAL_PREREQUISITES if not os.path.exists(path)]
    if shutil.which("dbus-run-session") is None:
        missing.insert(0, "dbus-run-session (dbus)")
    if missing:
        skip("portal-packages", f"No {', no '.join(missing)} here: skipping the checks of where xdg-desktop-portal "
             f"routes each interface under niri, COSMIC, XFCE and Wayfire.", out_errors)
        return
    with tempfile.TemporaryDirectory() as workdir:
        ditana = os.path.join(workdir, "xdg")
        target = os.path.join(ditana, os.path.basename(PORTAL_CONFIG_DIR))
        if os.path.isdir(repo_path(PORTAL_CONFIG_DIR)):
            shutil.copytree(repo_path(PORTAL_CONFIG_DIR), target)
        else:
            os.makedirs(target)
        runs = {desktop: (desktop, ditana) for desktop in PORTAL_ROUTES}
        runs[NIRI_WITHOUT_DITANA] = ("niri", tempfile.mkdtemp(dir=workdir))
        routes, directories, found = {}, [], []
        for label, (desktop, config_dirs) in runs.items():
            result, problem, run = portal_routes(desktop, config_dirs, workdir)
            directories.append(run)
            if problem is None:
                routes[label] = result
            else:
                found.append(f"❌ xdg-desktop-portal under {label}: {problem}.")
        check_portal_runs_leave_nothing(directories, found)
        if not found:
            implemented = {portal: portal_interfaces(f'{PORTAL_DATA_DIR}/portals/{portal}.portal')
                           for portal in WAYFIRE_DEFAULT}
            check_portals_niri(routes, found)
            check_portals_niri_file_chooser_only(routes, found)
            check_portals_without_gnome(routes, found)
            check_portals_wayfire(routes, implemented, found)
        out_errors.extend(found)


print("🔍 Checking where xdg-desktop-portal routes each interface under niri, COSMIC, XFCE and Wayfire...")
portal_errors = []
check_niri_portal_setting(settings, portal_errors)
check_wayfire_portal_settings(settings, portal_errors)
check_portals(portal_errors)
for line in portal_errors:
    print(line)
if portal_errors:
    errors = True

# ---------------------------------------------------------------------------
# The portals that every login stops.
#
# xdg-desktop-portal reads XDG_CURRENT_DESKTOP solely at startup. With lingering
# enabled, the user manager persists beyond logout, and the portal remains
# active as well, because XFCE never activates graphical-session.target, of
# which xdg-desktop-portal.service is PartOf. Consequently,
# install-desktop-environment stops the frontend, the user units of the portal
# backends, and a nautilus initiated by dbus-broker, before every session
# starts, each via an individual systemctl command.
# ---------------------------------------------------------------------------

# The unit for the portal frontend, which install-desktop-environment stops
# under this name.
PORTAL_FRONTEND_UNIT = 'xdg-desktop-portal.service'

# The transient units beneath which dbus-broker runs a nautilus launched via
# D-Bus, named using the unique name of its launcher, the D-Bus service, and a
# counter, as in dbus-:1.2-org.gnome.Nautilus@0.service.
NAUTILUS_TRANSIENT_UNITS = 'dbus-*-org.gnome.Nautilus@*.service'

# The transient units under which dbus-broker runs a nautilus started through
# org.freedesktop.FileManager1: dbus-broker names the unit after the D-Bus name
# used for launching, rather than after the program, as seen in
# dbus-:1.2-org.freedesktop.FileManager1@0.service. The pattern also matches a
# different file manager that dbus-broker starts in this way.
FILE_MANAGER_TRANSIENT_UNITS = 'dbus-*-org.freedesktop.FileManager1@*.service'


def shell_commands(line):
    """The commands of LINE, split as bash splits them at each ;, &&, || and | that is neither quoted nor escaped, each with whether it always runs.

    A quoted string and an escaped character are matched as a whole, so
    that an operator inside them ends no command, and so is the redirection
    >|, which writes to a file even where noclobber is set: its | is no
    pipe. An unbalanced quote leaves a command that shlex.split() refuses.

    The first command of a line always runs, and so does one after ;. One
    after && or || runs only depending on how the command before it ends,
    and one after | runs whenever the command before it runs: bash binds |
    before && and ||, and those before ;. In a && b | c; d, b and c run
    only if a succeeds, and d runs in any case.
    """
    commands, start, always = [], 0, True
    for match in re.finditer(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|>\||(&&|\|\||[;|])""", line):
        if match.group(1):
            commands.append((line[start:match.start()], always))
            start = match.end()
            if match.group(1) != "|":
                always = match.group(1) == ";"
    return [*commands, (line[start:], always)]


def systemctl_calls(lines):
    """Each systemctl --user command in LINES that always runs, as (verb, units or patterns), in their order.

    Each line is split into its commands by shell_commands(), so that a
    || true after a stop, or a second command after ;, && or |, adds no
    words to the units of the stop before it. A command counts when it
    always runs, its first word is systemctl and --user is among its
    options; its verb is the first word that is no option. Its words are
    split as bash splits them, and a redirection such as 2>/dev/null and
    the options are left out. Without --user, systemctl asks the manager of
    the system, which runs no portal and no notification daemon. A command
    that names several units shows them all. A command after && or || runs
    only depending on how the command before it ends, and does not count.
    An if around a line is control flow as well, which this does not
    follow.
    """
    calls = []
    for line in lines:
        for command, always in shell_commands(line):
            if not always:
                continue
            try:
                words = [word for word in shlex.split(command) if not re.match(r"\d*>|&>", word)]
            except ValueError:
                continue
            rest = [word for word in words[1:] if not word.startswith("-")]
            if words[:1] == ["systemctl"] and "--user" in words and rest:
                calls.append((rest[0], rest[1:]))
    return calls


def stop_calls(lines):
    """The units or patterns named by each systemctl --user stop that systemctl_calls() finds in LINES, one list per such command."""
    return [units for verb, units in systemctl_calls(lines) if verb == "stop"]


def check_stop_calls(out_errors):
    """stop_calls() finds the units or patterns of each systemctl --user stop that always runs, without its redirection and options, and nothing in any other command.

    check_portal_stops rests on it. A stop without --user reaches the
    manager of the system, which runs no portal, and must not count, nor
    must another verb or a line that merely mentions systemctl. A
    redirection is no unit, and a command that stops two units has to show
    both, so that the check sees that they share a call.

    A line holds more than one command where ;, &&, || or | separate
    them. Read as one command, the line
    systemctl --user stop xdg-desktop-portal.service 2>/dev/null || true
    showed || and true among the units, and the check reported the portal
    as stopped only in a call shared with them, although that stop names
    it alone. Each stop in a line is a call of its own, and an operator
    that is quoted or escaped separates nothing: there the line is one
    command, as bash reads it.

    A stop after && or || runs only depending on how the command before it
    ends. In the line
    systemctl --user stop xdg-desktop-portal-wlr.service && systemctl --user stop org.freedesktop.impl.portal.desktop.cosmic.service
    the first stop fails on a system without Wayfire, which has no
    xdg-desktop-portal-wlr, and cosmic is never stopped. Counted as a
    stop, the second would let the check pass. Such a stop must not count,
    and neither must one that a | joins to a command after && or ||,
    because bash binds | before && and ||. A ; ends the dependence, and a
    stop after it counts again. Each probe line is checked on its own, so
    that a failure names the line.
    """
    expected = {
        "systemctl --user stop probe-a.service 2>/dev/null": [["probe-a.service"]],
        "systemctl --user --no-block stop 'dbus-*-org.probe.B@*.service' &>/dev/null":
            [["dbus-*-org.probe.B@*.service"]],
        "systemctl --user stop probe-c.service probe-d.service": [["probe-c.service", "probe-d.service"]],
        "systemctl stop probe-e.service": [],
        "systemctl --user restart probe-f.service": [],
        "echo systemctl --user stop probe-g.service": [],
        "systemctl --user stop probe-h.service 2>/dev/null || true": [["probe-h.service"]],
        "true; systemctl --user stop probe-i.service && systemctl --user stop probe-j.service | cat":
            [["probe-i.service"]],
        "systemctl --user stop 'probe-k;.service' \"probe-l||.service\" probe-m\\|.service":
            [["probe-k;.service", "probe-l||.service", "probe-m|.service"]],
        "false || systemctl --user stop probe-n.service": [],
        "true | systemctl --user stop probe-o.service | cat": [["probe-o.service"]],
        "true && true | systemctl --user stop probe-p.service": [],
        "false && true; systemctl --user stop probe-q.service": [["probe-q.service"]],
    }
    for line, calls in expected.items():
        got = stop_calls([line])
        if got != calls:
            out_errors.append(f"❌ stop_calls() finds {got!r} in the probe line {line!r}; expected {calls!r}.")


def check_portal_stops(all_settings, units, out_errors):
    """The login-commands of install-desktop-environment stop xdg-desktop-portal.service, every user unit of the portal backends and the transient units of nautilus under both of its D-Bus names, each with a systemctl --user stop of its own that names it alone and always runs.

    xdg-desktop-portal reads XDG_CURRENT_DESKTOP only when it starts, and
    routes by it until it ends. With lingering, which configure-lingering
    enables by default, the user manager outlives a logout, and the portal
    with it: xdg-desktop-portal.service is only
    PartOf=graphical-session.target, and XFCE never activates that target.
    A portal started under XFCE went on routing as under XFCE in a later
    niri session, ScreenCast to wlr instead of gnome, until the next
    reboot. A nautilus started through D-Bus runs as a transient unit of
    dbus-broker, bound to no session, and kept the old environment and
    org.freedesktop.FileManager1. install-desktop-environment is enabled
    with every desktop, and its login-commands run before every session
    starts, so the next call starts each of them again with the environment
    of the new session.

    dbus-broker names a transient unit after the D-Bus name that started
    it, not after the program: a nautilus started through
    org.gnome.Nautilus runs as dbus-:1.2-org.gnome.Nautilus@0.service, one
    started through org.freedesktop.FileManager1 as
    dbus-:1.2-org.freedesktop.FileManager1@0.service, and the pattern of
    the one misses the other. install-niri keeps the D-Bus service of
    nautilus for org.freedesktop.FileManager1 off the system, but the
    README tells how to bring it back, and a nautilus installed without
    install-niri has it. The second pattern also matches another file
    manager that dbus-broker starts through org.freedesktop.FileManager1
    as a transient unit, nemo for instance, and stops it as well: it keeps
    the environment of the session that started it just the same.

    systemctl puts the units of one call into a single transaction, and a
    unit whose package is not installed fails all of it: systemd 262
    reports "Unit ... not loaded", exits with 5 and stops none of the
    others, not even those that run. The desktops are a checklist, and the
    backends come with different ones of them: a system without Wayfire
    has no xdg-desktop-portal-wlr, and a call that also named its unit
    stopped nothing. A pattern matches only units that are loaded and
    cannot fail that way, but it gets a line of its own all the same. The
    calls come from stop_calls(), which splits a line into its commands,
    so a stop followed by || true still names its unit alone. A stop after
    && or || runs only depending on how the command before it ends, and
    counts as missing.

    UNITS maps each package of USER_UNIT_PACKAGES to its user units in the
    repositories, as check_no_extract() returns them, or is None where the
    file lists are skipped; the frontend and the two patterns of nautilus
    are checked either way.
    """
    setting = next((s for s in all_settings if s.get('name') == 'install-desktop-environment'), {})
    calls = stop_calls(setting.get('login-commands', []))
    wanted = [PORTAL_FRONTEND_UNIT, NAUTILUS_TRANSIENT_UNITS, FILE_MANAGER_TRANSIENT_UNITS]
    if units is not None:
        wanted += sorted(set().union(*(units[package] for package in PORTAL_BACKENDS)))
    for unit in wanted:
        if [unit] in calls:
            continue
        shared = sorted({other for call in calls if unit in call for other in call if other != unit})
        if shared:
            out_errors.append(f"❌ 'install-desktop-environment' stops {unit} only in a systemctl call with "
                              f"{', '.join(shared)}: a unit whose package is not installed fails the whole call, "
                              f"and none of them is stopped. Each needs a login-commands line of its own.")
        else:
            out_errors.append(f"❌ No login-commands line of 'install-desktop-environment' stops {unit} with "
                              f"'systemctl --user stop {unit}' that always runs, not after && or ||: started in "
                              f"one session, it keeps that session's environment in the next.")


def check_portal_units_in_repositories(units, out_errors):
    """In the repositories, xdg-desktop-portal still installs xdg-desktop-portal.service, and each portal backend installs a user unit.

    install-desktop-environment stops the frontend by that name, which
    check_portal_stops finds in its line whether the unit still exists or
    not: after a rename upstream, the line would stop nothing. A backend
    without a user unit would run as a transient unit of dbus-broker once
    started through D-Bus, which no line stops, and check_portal_stops
    would have no unit of it to ask for. The names of the backends' units
    come from their file lists because they need not follow the package:
    xdg-desktop-portal-cosmic installs
    org.freedesktop.impl.portal.desktop.cosmic.service. UNITS is what
    check_no_extract() returns.
    """
    if PORTAL_FRONTEND_UNIT not in units[PORTAL_FRONTEND]:
        out_errors.append(f"❌ {PORTAL_FRONTEND} no longer installs {USER_UNIT_DIR}{PORTAL_FRONTEND_UNIT} in the "
                          f"repositories, or is gone from them: the login-commands line of "
                          f"'install-desktop-environment' that stops it stops nothing.")
    for package in PORTAL_BACKENDS:
        if not units[package]:
            out_errors.append(f"❌ {package} installs no user unit in the repositories, or is gone from them: "
                              f"started through D-Bus, it would run as a transient unit of dbus-broker, which no "
                              f"login-commands line of 'install-desktop-environment' stops.")


def check_nautilus_without_user_unit(units, out_errors):
    """nautilus installs no user unit in the repositories.

    install-desktop-environment stops a nautilus started through D-Bus by
    its transient units, such as dbus-:1.2-org.gnome.Nautilus@0.service or
    dbus-:1.2-org.freedesktop.FileManager1@0.service, which dbus-broker
    creates because neither of its D-Bus services, org.gnome.Nautilus and
    org.freedesktop.FileManager1, names a user unit with SystemdService=.
    Should nautilus bring a user unit, its D-Bus services would most likely
    name it, as those of the portal backends name theirs, and a nautilus
    started through D-Bus would run under that unit, which neither pattern
    matches. UNITS is what check_no_extract() returns.
    """
    if units[NAUTILUS]:
        out_errors.append(f"❌ {NAUTILUS} installs the user units {', '.join(sorted(units[NAUTILUS]))} in the "
                          f"repositories: started through D-Bus, it may run under one of them rather than as a "
                          f"transient unit {NAUTILUS_TRANSIENT_UNITS} or {FILE_MANAGER_TRANSIENT_UNITS}, which is "
                          f"what 'install-desktop-environment' stops at login.")


print("🔍 Checking that every login stops the portals and a nautilus started through D-Bus...")
portal_stop_errors = []
check_stop_calls(portal_stop_errors)
check_portal_stops(settings, user_units, portal_stop_errors)
if user_units is not None:
    check_portal_units_in_repositories(user_units, portal_stop_errors)
    check_nautilus_without_user_unit(user_units, portal_stop_errors)
for line in portal_stop_errors:
    print(line)
if portal_stop_errors:
    errors = True

# ---------------------------------------------------------------------------
# The notification daemons that every login stops and resets.
#
# xfce4-notifyd shows the notifications under XFCE, mako those under niri and
# Wayfire, and the user units of both declare
# BusName=org.freedesktop.Notifications. systemd loads only one unit per bus
# name, and with lingering enabled, xfce4-notifyd.service stays loaded as failed
# after a logout from XFCE: mako.service was refused in the next session, and no
# notification arrived. Consequently, install-desktop-environment stops and
# resets both units before every session starts.
# ---------------------------------------------------------------------------


def check_systemctl_calls(out_errors):
    """systemctl_calls() tells a reset-failed from a stop, keeps the order of the two, and leaves out a command that runs only depending on the one before it.

    check_notification_daemon_stops rests on it: a reset-failed helps only
    after the stop of the same unit, whether the two stand in lines of
    their own or in a single one. A reset-failed without a unit resets
    every failed unit of the user and shows as one that names none, so that
    it does not pass for the reset of a certain unit. A systemctl without a
    verb only lists units, and one without --user asks the manager of the
    system.
    """
    cases = [
        (["systemctl --user stop probe-a.service 2>/dev/null",
          "systemctl --user reset-failed probe-a.service 2>/dev/null"],
         [("stop", ["probe-a.service"]), ("reset-failed", ["probe-a.service"])]),
        (["systemctl --user reset-failed probe-b.service probe-c.service; systemctl --user stop probe-b.service"],
         [("reset-failed", ["probe-b.service", "probe-c.service"]), ("stop", ["probe-b.service"])]),
        (["systemctl --user stop probe-d.service && systemctl --user reset-failed probe-d.service"],
         [("stop", ["probe-d.service"])]),
        (["systemctl --user reset-failed"], [("reset-failed", [])]),
        (["systemctl --user --failed", "systemctl reset-failed probe-e.service"], []),
    ]
    for lines, expected in cases:
        got = systemctl_calls(lines)
        if got != expected:
            out_errors.append(f"❌ systemctl_calls() finds {got!r} in the probe lines {lines!r}; expected "
                              f"{expected!r}.")


def check_notification_daemon_stops(all_settings, out_errors):
    """The login-commands of install-desktop-environment stop the user unit of each notification daemon with a systemctl --user stop that names it alone, and reset it afterwards with systemctl --user reset-failed.

    xfce4-notifyd.service and mako.service both declare
    BusName=org.freedesktop.Notifications, and systemd refuses a unit for
    as long as another one with its bus name is loaded: "Two services
    allocated for the same bus name org.freedesktop.Notifications, refusing
    operation." xfce4-notifyd exits with status 1 once X is gone, so that
    its unit fails at every logout from XFCE. With lingering, which
    configure-lingering enables by default, the user manager outlives the
    logout and keeps the failed unit loaded: in niri and Wayfire,
    dbus-broker then asked for mako.service in vain, and no notification
    arrived until the next reboot, neither one of notify-send nor one of
    /usr/lib/ditana/notify-desktop. mako ends with status 0 when its
    compositor goes, but where it crashed or could not read its
    configuration, mako.service stays failed as well. XFCE gets by even
    then: the PulseAudio plugin of its panel sends a query to that bus name
    right at the start of the session, and of the two D-Bus files for the
    name, dbus-broker takes the one of mako and starts mako.service, whose
    ExecCondition fails without WAYLAND_DISPLAY. That leaves the unit
    inactive instead of failed, systemd unloads it, and xfce4-notifyd runs
    in its own unit as usual. Without that plugin, systemd refuses
    xfce4-notifyd.service, and the autostart entry of xfce4-notifyd runs
    the daemon without the unit. With the lines for mako.service, XFCE
    depends on neither.

    A stop alone does not help: it leaves a failed unit failed, and only
    reset-failed makes it inactive, whereupon systemd unloads it. A reset
    alone does nothing to a daemon that still runs, and its unit keeps the
    bus name. The reset comes after the stop, since a daemon that does not
    end in time leaves its unit failed by that very stop. Each stop needs a
    call of its own, for the reason check_portal_stops gives: the desktops
    are a checklist, and a unit whose package is not installed fails the
    whole call. reset-failed goes through the units of a call one by one
    and resets those it finds, so it may name others as well.
    """
    setting = next((s for s in all_settings if s.get('name') == 'install-desktop-environment'), {})
    calls = systemctl_calls(setting.get('login-commands', []))
    for _, package, unit in NOTIFICATION_DAEMONS:
        if unit is None:
            continue
        stops = [i for i, call in enumerate(calls) if call == ("stop", [unit])]
        resets = [i for i, (verb, units) in enumerate(calls) if verb == "reset-failed" and unit in units]
        if not stops:
            out_errors.append(f"❌ No login-commands line of 'install-desktop-environment' stops {unit} with a "
                              f"'systemctl --user stop {unit}' that names it alone and always runs, not after && or "
                              f"||: as long as {package} still runs, the notification daemon of the next desktop "
                              f"cannot start.")
        if not resets or stops and resets[-1] < stops[-1]:
            out_errors.append(f"❌ No login-commands line of 'install-desktop-environment' resets {unit} "
                              f"{'after its stop ' if stops else ''}with a 'systemctl --user reset-failed {unit}' that "
                              f"always runs, not after && or ||: once failed, it stays loaded beyond the logout, and "
                              f"systemd refuses the notification daemon of the next desktop, whose unit has the same "
                              f"bus name.")


def check_notification_daemon_order(all_settings, out_errors):
    """The login-commands of install-desktop-environment reset xfce4-notifyd.service before they stop mako.service.

    systemctl stop loads a unit that is not loaded. At every login after
    an XFCE session, xfce4-notifyd.service is still loaded as failed, and
    until it is reset, systemd refuses mako.service even for a stop. That
    leaves a warning in the journal, "Failed to put bus name to hashmap",
    and an error, the same "Two services allocated for the same bus name"
    that used to go with the missing notifications, though nothing is
    missing any more. Once it is reset, systemd has unloaded it and loads
    mako.service without a word. reset-failed loads nothing, so the order
    of the resets does not matter. NOTIFICATION_DAEMONS lists the daemons
    in the order meant here.
    """
    setting = next((s for s in all_settings if s.get('name') == 'install-desktop-environment'), {})
    calls = systemctl_calls(setting.get('login-commands', []))
    daemon_units = [unit for _, _, unit in NOTIFICATION_DAEMONS if unit is not None]
    for first, second in zip(daemon_units, daemon_units[1:]):
        resets = [i for i, (verb, units) in enumerate(calls) if verb == "reset-failed" and first in units]
        stops = [i for i, (verb, units) in enumerate(calls) if verb == "stop" and second in units]
        if resets and stops and stops[0] < resets[0]:
            out_errors.append(f"❌ The login-commands of 'install-desktop-environment' stop {second} before they reset "
                              f"{first}: where {first} is still loaded as failed from the session before, systemd "
                              f"refuses {second} even for the stop and writes that to the journal as an error.")


def check_notification_daemon_settings(all_settings, out_errors):
    """install-xfce still installs xfce4-notifyd, install-niri-or-wayfire mako, and install-cosmic cosmic-notifications.

    The login-commands name the units of the daemons these settings bring.
    Should niri and Wayfire get another one, such as swaync or dunst, its
    unit would declare the same bus name, and the change of desktop would
    fail again, while the line for mako.service went on stopping nothing
    without a word. The new daemon belongs in NOTIFICATION_DAEMONS then,
    and check_notification_daemon_stops asks for its lines.
    """
    by_name = {setting.get('name'): setting for setting in all_settings}
    for name, package, _ in NOTIFICATION_DAEMONS:
        if package not in by_name.get(name, {}).get('arch-packages', []):
            out_errors.append(f"❌ '{name}' no longer installs {package}: the notification daemon in its place belongs "
                              f"in NOTIFICATION_DAEMONS, and its user unit in the login-commands of "
                              f"'install-desktop-environment'.")


def check_notification_daemon_units(units, out_errors):
    """In the repositories, xfce4-notifyd installs xfce4-notifyd.service and mako installs mako.service, each as its only user unit, and cosmic-notifications installs none.

    The login-commands stop and reset the units by these names, and after a
    rename upstream they would do so in vain and without a word, since
    their stderr goes to /dev/null. A further unit of one of the daemons
    may declare the bus name as well and then needs lines of its own. So
    does one of cosmic-notifications, should it get one: cosmic-session
    starts that daemon itself so far, and nothing of it stays loaded after
    a logout. UNITS is what check_no_extract() returns.
    """
    for _, package, unit in NOTIFICATION_DAEMONS:
        if unit is not None and unit not in units[package]:
            out_errors.append(f"❌ {package} no longer installs {USER_UNIT_DIR}{unit} in the repositories, or is gone "
                              f"from them: the login-commands lines of 'install-desktop-environment' that stop and "
                              f"reset it do nothing.")
        for other in sorted(units[package] - {unit}):
            out_errors.append(f"❌ {package} installs {USER_UNIT_DIR}{other} in the repositories: where that unit "
                              f"declares BusName=org.freedesktop.Notifications, 'install-desktop-environment' has to "
                              f"stop and reset it at login, as it does the units in NOTIFICATION_DAEMONS.")


print("🔍 Checking that every login stops and resets the notification daemons...")
notification_errors = []
check_systemctl_calls(notification_errors)
check_notification_daemon_stops(settings, notification_errors)
check_notification_daemon_order(settings, notification_errors)
check_notification_daemon_settings(settings, notification_errors)
if user_units is not None:
    check_notification_daemon_units(user_units, notification_errors)
for line in notification_errors:
    print(line)
if notification_errors:
    errors = True

# ---------------------------------------------------------------------------
# Every file that a setting puts into /etc/sudoers.d/ has the mode 0440.
#
# sudo reads a file there with another mode as well, as long as neither its
# group nor others can write to it, but visudo -c reports each file whose mode
# is not 0440 with "bad permissions, should be mode 0440" at every check, and
# whoever reads that looks for the fault in their own files.
# ---------------------------------------------------------------------------

SUDOERS_DIR = '/etc/sudoers.d/'
SUDOERS_MODE = 0o440

# /etc/sudoers.d as a script line names it, alone or with a path in it, and as
# a >, >> or >| in the line writes to it. A path ends at a blank, a backtick
# and an operator of bash. A path that comes after a quote ends at the next
# quote as well, so that it takes in neither the quote that closes it nor the
# path after it. In any other path a quoted part belongs to the name, as in
# /etc/sudoers.d/50-"$N", and unquoted() takes away its quotes. A name that
# goes on after sudoers.d, as /etc/sudoers.d.probe does, is that of another
# directory.
SUDOERS_PATH = (r"(?<=['\"])/etc/sudoers\.d(?![\w.-])(?:/[^\s'\"`;|&<>()]*)?"
                r"|(?<![\w./'\"-])/etc/sudoers\.d(?![\w.-])(?:/(?:[^\s'\"`;|&<>()]|'[^']*'|\"(?:\\.|[^\"\\])*\")*)?")
SUDOERS_PATH_RE = re.compile(SUDOERS_PATH)
SUDOERS_WRITE_RE = re.compile(rf">>?\|?[ \t]*['\"]?({SUDOERS_PATH})")

# What makes a name in /etc/sudoers.d/ one that a line fills in only when it
# runs: a $ starts a variable of bash or of Raku and an @ an array of Raku,
# braces hold Raku code or a brace expansion of bash, and a backslash starts an
# escape of either.
SUDOERS_FILLED_IN_RE = re.compile(r"[$@{}\\]")

# An option of chmod: a long one, or one or more short ones after a single -.
# chmod takes any other word that starts with -, such as -r or -w,o+w, for a
# mode.
CHMOD_OPTION_RE = re.compile(r"--.+|-[cfhvHLPR]+")


def command_words(command):
    """The words of COMMAND as bash splits them, or as blanks separate them where a quote is left open."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def unquoted(text):
    """TEXT without the quotes around each of its quoted parts, as bash reads a word."""
    return re.sub(r"""'([^']*)'|"((?:\\.|[^"\\])*)\"""",
                  lambda match: match.group(1) if match.group(1) is not None else match.group(2), text)


def sudoers_paths(regex, command):
    """The paths that REGEX, SUDOERS_PATH_RE or SUDOERS_WRITE_RE, finds in COMMAND, each without its quotes."""
    return [unquoted(path) for path in regex.findall(command)]


def sudoers_path_kind(path):
    """What PATH, as sudoers_paths() finds it, names: 'directory' for /etc/sudoers.d itself, 'expression' for a file whose name the line fills in only when it runs, and 'file' for a file whose name stands in the line."""
    name = path[len(SUDOERS_DIR):]
    if not name:
        return 'directory'
    return 'expression' if SUDOERS_FILLED_IN_RE.search(name) else 'file'


def sudoers_commands(setting):
    """Each command in a script field of SETTING that names /etc/sudoers.d, alone or with a path in it, as (field, line, command, always, words, program), in the order of the fields and their lines.

    shell_commands() splits a line into its commands and tells whether a
    command always runs, command_words() splits a command into its words,
    and PROGRAM is the name of the first. A line in backticks is read
    without them, as sudoers_mode_faults() tells.
    """
    commands = []
    for field in INTERP_LIST_FIELDS:
        for line in setting.get(field, []):
            text = line.strip()
            if is_backtick_code(text):
                text = text[1:-1]
            for command, always in shell_commands(text):
                if SUDOERS_PATH_RE.search(command):
                    words = command_words(command)
                    program = os.path.basename(words[0]) if words else ""
                    commands.append((field, line, command, always, words, program))
    return commands


def sudoers_files(setting):
    """The files that SETTING puts into /etc/sudoers.d/: those in its files, and each that a command of its chroot-script other than a chmod or a chown writes with >, >> or >| under a name that stands in the line."""
    written = {path for field, _, command, _, _, program in sudoers_commands(setting)
               if field == 'chroot-script' and program not in ('chmod', 'chown')
               for path in sudoers_paths(SUDOERS_WRITE_RE, command) if sudoers_path_kind(path) == 'file'}
    return written.union(path for path in setting.get('files', []) if path.startswith(SUDOERS_DIR))


def chmod_operands(words):
    """The mode and the files of the chmod whose words are WORDS, as GNU chmod reads them, the mode None where there is none.

    A word that CHMOD_OPTION_RE matches is an option, wherever it stands.
    chmod takes any other word that starts with -, such as -r or -w,o+w,
    for a mode rather than an option, and then every operand is a file;
    otherwise the first operand is the mode. A word after -- is an operand
    whatever it starts with, and so is a - alone.
    """
    modes, operands, options = [], [], True
    for word in words[1:]:
        if options and word == '--':
            options = False
        elif options and word.startswith('-') and word != '-':
            if not CHMOD_OPTION_RE.fullmatch(word):
                modes.append(word)
        else:
            operands.append(word)
    if modes:
        return ','.join(modes), operands
    return (operands[0], operands[1:]) if operands else (None, [])


def sudoers_mode_faults(setting):
    """What leaves a file that SETTING puts into /etc/sudoers.d/ without the mode 0440, as (path, kind, message).

    A setting puts a file there by shipping it in its files, which the
    installer copies with the mode of the checkout before any chroot-script
    runs, or by a chroot-script line that writes it with >, >> or >|, as
    sudoers_files() finds them. A write creates the file with the mode the
    umask leaves where it does not exist yet, and leaves the mode of one
    that does alone. The mode then comes from a chmod in the chroot-script
    of the same setting: its commands run in their order, a chmod before
    the file exists fails and changes nothing, and the last chmod that
    names the file decides. It counts only where it always runs, as
    shell_commands() tells, since one after && or || runs only depending
    on how the command before it ends, and only an octal mode is read. A
    word such as -r or -w,o+w is a mode to chmod and no option, and
    chmod_operands() reads it as chmod does. A file left with another mode,
    or with one the check cannot tell, is a fault of the kind 'mode'.

    The check knows the files of a setting only by their names, through
    its files and the redirections of its chroot-script, and could not
    tell the mode that any other mention of /etc/sudoers.d leaves. So each
    such mention is a fault of its own: of the directory alone, as in
    cp x /etc/sudoers.d/, install -t /etc/sudoers.d or cd /etc/sudoers.d,
    after which a file lands there under a name the line does not give
    ('directory'); of a file whose name the line fills in only when it
    runs ('expression'); in a chroot-script command that is neither a
    chmod nor a chown and does not write the file with >, >> or >|, a tee
    or a cp for instance ('command'); in a script field other than
    chroot-script ('field'); and in a chmod or chown of a file the setting
    neither ships nor writes ('stray').

    A line in backticks is read without them. The installer evaluates it
    with Raku's qq, which replaces not only what stands in braces but also
    a $variable, an @array and a backslash sequence, and hands the result
    to bash, which has variables, brace expansions and escapes of its own.
    A name in /etc/sudoers.d/ that holds a $, an @, a brace or a backslash
    is therefore taken for one that the line fills in only when it runs,
    in backticks or not, although bash alone leaves an @ as it is. A
    quoted part of a name belongs to it, as bash reads it, so that
    /etc/sudoers.d/"$N" is such a name as well.
    """
    shipped = [path for path in setting.get('files', []) if path.startswith(SUDOERS_DIR)]
    owned = sudoers_files(setting)
    exists = set(shipped)
    state = {path: (None, "it comes from files, which the installer copies with the mode of the checkout, and git "
                          "records no mode but the executable bit") for path in shipped}
    faults = []
    for field, line, command, always, words, program in sudoers_commands(setting):
        named = []
        for path in sudoers_paths(SUDOERS_PATH_RE, command):
            kind = sudoers_path_kind(path)
            if kind == 'directory':
                faults.append((path, kind, f"names the directory {SUDOERS_DIR} itself in {line!r}, not a file in "
                                           f"it: the check follows a file there only by its name, and could not "
                                           f"tell which file the line puts there or touches, nor the mode it "
                                           f"leaves."))
            elif kind == 'expression':
                faults.append((path, kind, f"names a file in {SUDOERS_DIR} in {line!r} whose name the line fills "
                                           f"in only when it runs, from a variable, Raku code or an escape: the "
                                           f"check could not tell which file that is, nor the mode the line "
                                           f"leaves."))
            else:
                named.append(path)
        if field != 'chroot-script':
            faults += [(path, 'field', f"names {path} in its {field}: {line!r}. The check follows a file in "
                                       f"{SUDOERS_DIR} only through files and chroot-script, and could not tell "
                                       f"the mode this line leaves.") for path in named]
            continue
        if program in ('chmod', 'chown'):
            faults += [(path, 'stray', f"names {path} in its {program} {line!r}, but neither ships nor writes the "
                                       f"file: chroot-script lines of different settings run in no defined order, "
                                       f"so the {program} belongs to the setting that puts the file there.")
                       for path in named if path not in owned]
            mode, files = chmod_operands(words) if program == 'chmod' else (None, [])
            for path in files:
                if path not in owned:
                    continue
                if not always:
                    state[path] = (None, f"the chmod in {line!r} runs only depending on how the command before "
                                         f"it ends")
                elif mode.startswith('-'):
                    state[path] = (None, f"the chmod in {line!r} gives the mode {mode}, a symbolic one that chmod "
                                         f"takes for a mode rather than an option, and the check reads only an "
                                         f"octal mode")
                elif not re.fullmatch(r'[0-7]+', mode):
                    state[path] = (None, f"the chmod in {line!r} gives no octal mode, the only kind the check "
                                         f"reads")
                else:
                    state[path] = (int(mode, 8), f"the chmod in {line!r} sets {mode}")
            continue
        targets = [path for path in sudoers_paths(SUDOERS_WRITE_RE, command) if sudoers_path_kind(path) == 'file']
        for path in targets:
            if path not in exists:
                exists.add(path)
                state[path] = (None, f"{line!r} creates it with the mode the umask leaves")
        faults += [(path, 'command', f"names {path} in {line!r}, which is neither a chmod nor a chown and does "
                                     f"not write the file with >, >> or >|, so the check could not tell the mode "
                                     f"it leaves.") for path in named if path not in targets]
    for path in sorted(owned):
        mode, reason = state[path]
        if mode != SUDOERS_MODE:
            faults.append((path, 'mode', f"leaves {path} without the mode 0440 that visudo -c demands: {reason}. A "
                                         f"'chmod 440 {path}' in its chroot-script, after any line that creates the "
                                         f"file, sets it."))
    return faults


def check_sudoers_mode_faults(out_errors):
    """sudoers_mode_faults() reports each file in /etc/sudoers.d/ that a setting leaves without the mode 0440, and each mention of the directory or of a file in it that it cannot follow, and nothing else.

    check_sudoers_modes rests on it, and on the settings alone it would
    also pass if it saw no file at all. Each probe gives the fields of a
    setting and the faults expected, as (path, kind). The first is what
    10-ditana-editor and pwfeedback did until their settings gained a
    chmod. A leading zero, an option, the -- that ends the options and
    quotes change nothing about a chmod, and neither do backticks around
    the line or a command before it on the same line after ;, whereas a
    chmod after && runs only depending on how the command before it ends.
    A symbolic mode is left unread on purpose, even one that amounts to
    0440: the rule is chmod 440, which a reader of the settings can check
    at a glance. -r and -w,o+w look like options but are symbolic modes,
    and after a chmod 440 they leave the file with 0000 and 0442, which
    passed while the check took them for options. A file written with >,
    >> or >| after its chmod is a fault only where the write creates it:
    one that is already there keeps its mode, and a chmod before the file
    exists fails. The probe in backticks is the line of sudo-timeout,
    which writes 99-timeout. shell_commands() used to cut >| at its |, and
    then the line seemed to name the file without writing it. A tee writes
    a file the check knows nothing of, and so does a line of
    early-chroot-script, and a chmod of a file the setting neither ships
    nor writes belongs to another setting or to none: each is reported.

    So is the directory alone, which cp, install -t and cd name to put a
    file there under a name the line does not give: such a file went
    through with 0644. So is a file whose name the line fills in only when
    it runs, from a variable of bash, $N or ${N}, or in a line in backticks
    from Raku code, an @array or a backslash sequence. Such a name went
    through where it began with Raku code, ${N} and 50-{...} were followed
    as files named $ and 50-, and $N as one named $N. shellcheck lets a
    variable of bash through only in quotes, as in /etc/sudoers.d/"$N" or
    /etc/sudoers.d/50-"$N", and a quoted part belongs to the name as bash
    reads it, so that a quoted name is the file it names. A path in quotes
    ends with them, and a second one in the same line is a path of its
    own. Nothing outside /etc/sudoers.d/ is reported.
    """
    probe, other = SUDOERS_DIR + 'probe', SUDOERS_DIR + 'other'
    raku = "{Settings.instance.get('user-name')}"
    cases = [
        ({'files': [probe]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"chmod 440 {probe}"]}, []),
        ({'files': [probe], 'chroot-script': [f"chmod 0440 {probe}"]}, []),
        ({'files': [probe], 'chroot-script': [f"chmod -v 440 '{probe}'"]}, []),
        ({'files': [probe], 'chroot-script': [f"chmod -- 440 {probe}"]}, []),
        ({'files': [probe], 'chroot-script': [f"`chmod 440 {probe}`"]}, []),
        ({'files': [probe], 'chroot-script': [f"true; chmod 440 {probe}"]}, []),
        ({'files': [probe], 'chroot-script': [f"chmod 644 {probe}"]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"chmod u=r,g=r,o= {probe}"]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"chmod 440 {probe}", f"chmod -r {probe}"]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"chmod 440 {probe}", f"chmod -w,o+w {probe}"]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"true && chmod 440 {probe}"]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"chmod 440 {probe}", f"chmod 644 {probe}"]}, [(probe, 'mode')]),
        ({'files': [probe], 'chroot-script': [f"chmod 440 {probe}", f"echo x >> {probe}"]}, []),
        ({'chroot-script': [f"`echo 'Defaults timestamp_timeout={{Settings.instance.get('sudo-timeout')}}' > {probe}`",
                            f"chmod 440 {probe}", f"chown root:root {probe}"]}, []),
        ({'chroot-script': [f"echo x >{probe}; chmod 440 {probe}"]}, []),
        ({'chroot-script': [f"echo x >| {probe}", f"chmod 440 {probe}"]}, []),
        ({'chroot-script': [f"echo x > {probe}", f"chown root:root {probe}"]}, [(probe, 'mode')]),
        ({'chroot-script': [f"chmod 440 {probe}", f"echo x > {probe}"]}, [(probe, 'mode')]),
        ({'chroot-script': [f"echo x | tee {probe}", f"chmod 440 {probe}"]}, [(probe, 'command'), (probe, 'stray')]),
        ({'early-chroot-script': [f"echo x > {probe}"], 'chroot-script': [f"chmod 440 {probe}"]},
         [(probe, 'field'), (probe, 'stray')]),
        ({'files': [probe], 'chroot-script': [f"chmod 440 {other}"]}, [(other, 'stray'), (probe, 'mode')]),
        ({'chroot-script': [f"cp /usr/share/doc/sudo/probe {SUDOERS_DIR}"]}, [(SUDOERS_DIR, 'directory')]),
        ({'chroot-script': ["install -m 440 -t /etc/sudoers.d probe"]}, [('/etc/sudoers.d', 'directory')]),
        ({'chroot-script': ["cd /etc/sudoers.d && echo x > probe"]}, [('/etc/sudoers.d', 'directory')]),
        ({'chroot-script': [f"echo x > {probe}$N", f"chmod 440 {probe}$N"]}, [(probe + '$N', 'expression')] * 2),
        ({'chroot-script': [f"echo x > {probe}${{N}}", f"chmod 440 {probe}${{N}}"]},
         [(probe + '${N}', 'expression')] * 2),
        ({'chroot-script': [f'echo x > {SUDOERS_DIR}"$N"', f'chmod 440 {SUDOERS_DIR}"$N"']},
         [(SUDOERS_DIR + '$N', 'expression')] * 2),
        ({'chroot-script': [f'echo x > {SUDOERS_DIR}50-"$N"', f'chmod 440 {SUDOERS_DIR}50-"$N"']},
         [(SUDOERS_DIR + '50-$N', 'expression')] * 2),
        ({'chroot-script': [f'echo x > {SUDOERS_DIR}"probe"', f'chmod 440 {SUDOERS_DIR}"probe"']}, []),
        ({'chroot-script': [f'echo x > "{probe}"', f"chmod 440 {probe}"]}, []),
        ({'files': [probe, other], 'chroot-script': [f"chmod 440 '{probe}' '{other}'"]}, []),
        ({'chroot-script': [f"`echo x > {SUDOERS_DIR}50-{raku}`", f"`chmod 440 {SUDOERS_DIR}50-{raku}`"]},
         [(SUDOERS_DIR + '50-{Settings.instance.get', 'expression')] * 2),
        ({'chroot-script': [f"`echo x > {SUDOERS_DIR}{raku}`"]},
         [(SUDOERS_DIR + '{Settings.instance.get', 'expression')]),
        ({'chroot-script': [f"`echo x > {probe}@names[0]`"]}, [(probe + '@names[0]', 'expression')]),
        ({'chroot-script': [f"`echo x > {probe}\\x41`"]}, [(probe + '\\x41', 'expression')]),
        ({'files': ['/etc/sudoers'], 'chroot-script': ["echo x > /etc/sudoers.d.probe"]}, []),
    ]
    for setting, expected in cases:
        got = [(path, kind) for path, kind, _ in sudoers_mode_faults(setting)]
        if sorted(got) != sorted(expected):
            out_errors.append(f"❌ sudoers_mode_faults() finds {got!r} for the probe setting {setting!r}; expected "
                              f"{expected!r}.")


def check_sudoers_modes(all_settings, out_errors):
    """Every file that a setting puts into /etc/sudoers.d/ gets the mode 0440 from a chmod 440 in the chroot-script of the same setting.

    git records no mode of a file but the executable bit, so a file has the
    mode that the umask leaves in the checkout from which the CI packs the
    archive of the configuration, 0644 under its umask 022, and the
    installer copies the files of a setting with that mode.
    10-ditana-editor and pwfeedback were installed that way, 0644
    root:root, until their settings gained a chmod: sudo read them, but
    visudo -c reported both as "bad permissions, should be mode 0440" at
    every check. 99-timeout, which the chroot-script of sudo-timeout
    writes, had its chmod 440 from the start, since a file that a
    chroot-script creates gets the mode the umask leaves. The chmod
    belongs to the setting that puts the file there, after the line that
    creates it: chroot-script lines of different settings run in no
    defined order, and a chmod in another setting could run before the
    file exists, or where the setting that ships it is off and the file
    never comes. Either way the chmod fails, and chroot-install.sh runs the
    lines under set -e. No chown is needed: the installer copies the files
    as root, and the chroot-script runs as root. What counts as putting a
    file there and as setting its mode is up to sudoers_mode_faults(),
    which check_sudoers_mode_faults pins down.
    """
    for s in all_settings:
        for _, _, message in sudoers_mode_faults(s):
            out_errors.append(f"❌ Setting '{s.get('name', 'unknown')}' {message}")


print("🔍 Checking that every file in /etc/sudoers.d/ gets the mode 0440...")
sudoers_errors = []
check_sudoers_mode_faults(sudoers_errors)
check_sudoers_modes(settings, sudoers_errors)
for line in sudoers_errors:
    print(line)
if sudoers_errors:
    errors = True

# ---------------------------------------------------------------------------
# sudo reads every file that a setting puts into /etc/sudoers.d/.
#
# sudo skips a file there whose name contains a dot or ends with ~, without a
# word, and it does not take what it cannot parse in a file there. Either way a
# new installation gets a file that does not do what its setting promises.
# ---------------------------------------------------------------------------


def sudo_skips(path):
    """Whether sudo skips PATH, a file in /etc/sudoers.d/, when it reads the directory: its name there contains a dot or ends with ~."""
    name = path[len(SUDOERS_DIR):]
    return '.' in name or name.endswith('~')


def sudoers_name_faults(setting):
    """The files that SETTING puts into /etc/sudoers.d/, as sudoers_files() finds them, that sudo skips, in sorted order."""
    return sorted(path for path in sudoers_files(setting) if sudo_skips(path))


def check_sudoers_name_faults(out_errors):
    """sudoers_name_faults() finds each file that a setting ships or writes into /etc/sudoers.d/ under a name that sudo skips, and nothing else.

    check_sudoers_names rests on it, and on the settings alone it would
    also pass if it found no file at all. Each probe gives the fields of a
    setting and the files expected. A dot counts anywhere in the name, a ~
    only at its end, as sudo reads the names. A file that a chroot-script
    line writes counts as one from files does, whereas a chmod puts no file
    there: sudoers_mode_faults() reports a chmod of a file the setting
    neither ships nor writes.
    """
    probe = SUDOERS_DIR + 'probe'
    cases = [
        ({'files': [probe]}, []),
        ({'files': [probe + '.conf']}, [probe + '.conf']),
        ({'files': [probe + '~']}, [probe + '~']),
        ({'files': [SUDOERS_DIR + 'pro~be']}, []),
        ({'chroot-script': [f"echo x > {probe}.conf", f"chmod 440 {probe}.conf"]}, [probe + '.conf']),
        ({'chroot-script': [f"chmod 440 {probe}.conf"]}, []),
    ]
    for setting, expected in cases:
        got = sudoers_name_faults(setting)
        if got != expected:
            out_errors.append(f"❌ sudoers_name_faults() finds {got!r} for the probe setting {setting!r}; expected "
                              f"{expected!r}.")


def check_sudoers_names(all_settings, out_errors):
    """No setting puts a file into /etc/sudoers.d/ under a name that contains a dot or ends with ~.

    sudo reads the directory through the @includedir in /etc/sudoers and
    skips such a file without a word, so as to leave out what editors and
    package managers keep beside a file, such as a backup that ends with ~
    or a .pacnew. A pwfeedback.conf would be installed and never read, and
    nothing would tell. Which files a setting puts there is up to
    sudoers_files(), as for the mode.
    """
    for s in all_settings:
        for path in sudoers_name_faults(s):
            out_errors.append(f"❌ Setting '{s.get('name', 'unknown')}' puts {path} into {SUDOERS_DIR}, but sudo "
                              f"skips a file there whose name contains a dot or ends with ~, without a word: the "
                              f"file would never be read.")


def visudo_fault(visudo, path):
    """What VISUDO -c -f reports about the file PATH where it does not parse as a file of sudoers, None where it does.

    -f names the file, and visudo then checks its syntax alone, not its
    owner and mode, as it does where it checks /etc/sudoers: a file in the
    repository has the mode of the checkout and the owner who checked it
    out.
    """
    res = subprocess.run([visudo, "-c", "-f", path], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if res.returncode == 0:
        return None
    return res.stderr.strip() or res.stdout.strip() or f"visudo exits with {res.returncode}"


def check_visudo_fault(visudo, workdir, out_errors):
    """visudo_fault() reports a syntax error and an unknown Defaults entry, and passes a file that sudo parses, whatever its mode.

    check_sudoers_syntax rests on it, and on the shipped files alone it
    would also pass if visudo checked nothing. Each probe is the text of a
    file and whether visudo_fault() reports it: the line of
    10-ditana-editor, then the same line with its closing quote lost, and
    pwfeedback misspelt, a Defaults entry that sudo does not know. Each
    probe has the mode 0644 that the files have in the checkout, which
    visudo -c reports for a file in /etc/sudoers.d/ but must not report
    here.
    """
    cases = [
        ('Defaults env_keep += "EDITOR VISUAL"\n', False),
        ('Defaults env_keep += "EDITOR VISUAL\n', True),
        ("Defaults pwfeedbak\n", True),
    ]
    for number, (text, faulty) in enumerate(cases):
        path = os.path.join(workdir, f"probe-{number}")
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o644)
        fault = visudo_fault(visudo, path)
        if (fault is not None) != faulty:
            out_errors.append(f"❌ visudo_fault() finds {fault!r} in a probe file holding {text!r}; expected "
                              f"{'a fault' if faulty else 'none'}.")


def check_sudoers_syntax(all_settings, out_errors):
    """visudo -c -f parses every file that a setting ships into /etc/sudoers.d/, and the check skips where visudo is missing.

    visudo -c -f reads a file as sudo reads one, and needs no root for it.
    A file that sudo cannot parse would go into every new installation:
    sudo discards a line with a syntax error from the error to its end,
    since 1.9.3, so what the line sets is lost, and an older sudo refuses
    to run at all. sudo comes with base-devel, so the container of the CI
    has visudo, the check runs there, and its skip would be an error. A
    file that a chroot-script writes is left out, as its text comes about
    only when the line runs. A file that visudo cannot open is a fault as
    well, although the check of the referenced files reports a missing one
    too: passed over, it would let the check pass on files it never read.
    """
    visudo = shutil.which("visudo")
    if visudo is None:
        skip("visudo", "No visudo here: skipping the syntax check of the files that settings ship into "
             f"{SUDOERS_DIR}.", out_errors)
        return
    with tempfile.TemporaryDirectory() as workdir:
        check_visudo_fault(visudo, workdir, out_errors)
    shipped = {}
    for s in all_settings:
        for path in s.get('files', []):
            if path.startswith(SUDOERS_DIR):
                shipped.setdefault(path, []).append(s.get('name', 'unknown'))
    for path, names in sorted(shipped.items()):
        source = os.path.join("folders", path.lstrip("/"))
        fault = visudo_fault(visudo, source)
        if fault is not None:
            out_errors.append(f"❌ visudo -c -f does not parse {source}, which "
                              f"{' and '.join(repr(name) for name in names)} ship{'s' if len(names) == 1 else ''} "
                              f"to {path}: {fault}")


print("🔍 Checking that sudo reads every file in /etc/sudoers.d/...")
sudoers_read_errors = []
check_sudoers_name_faults(sudoers_read_errors)
check_sudoers_names(settings, sudoers_read_errors)
check_sudoers_syntax(settings, sudoers_read_errors)
for line in sudoers_read_errors:
    print(line)
if sudoers_read_errors:
    errors = True

# ---------------------------------------------------------------------------
# The weekly TRIM and the monthly scrub of every imported ZFS pool.
#
# enable-zfs-trim and enable-zfs-scrub each enable a timer whose service runs
# /usr/lib/ditana/zpool-maintenance with "trim" or "scrub". The script starts
# zfs-trim@POOL.service or zfs-scrub@POOL.service of zfs-utils for every pool
# that is imported at that moment, and leaves out a pool that asks for it or
# whose unit could not do its work. The checks run it with stand-ins for zpool
# and systemctl on a PATH that holds nothing but them and bash, so that no
# check can trim or scrub a pool, or start a unit, on the machine that runs
# them.
# ---------------------------------------------------------------------------

ZPOOL_MAINTENANCE = '/usr/lib/ditana/zpool-maintenance'

# Each operation, the setting that enables it, and when its timer runs.
ZPOOL_OPERATIONS = (("trim", "enable-zfs-trim", "weekly"), ("scrub", "enable-zfs-scrub", "monthly"))

# The duration a run of zpool-maintenance may take before a check considers it
# stalled. Every call of a stand-in starts a Python interpreter, and a run
# makes two or three calls for each pool.
ZPOOL_MAINTENANCE_TIMEOUT = 30

# A unit of zfs-utils that trims or scrubs a single pool, or the timer of one.
ZPOOL_UNIT_OF_ONE_POOL_RE = re.compile(r"\bzfs-(?:trim|scrub)(?:-weekly|-monthly)?@")

# What the stand-in for zpool writes to stderr where a query fails as a whole.
ZPOOL_FAILURE = "internal error: Input/output error"

# What zpool reports in place of each property of a vdev that has no ZAP of its
# own (EINVAL from vdev_prop_get), and of a drive that the kernel no longer
# finds, as one detached while zpool asks about it (ENOENT from
# zfs_ioc_vdev_get_props).
ZPOOL_NO_ZAP = "invalid argument for this pool operation"
ZPOOL_NO_SUCH_VDEV = "no such pool or dataset"

# The stand-in for zpool, which serves the pools of a scenario; see
# zpool_maintenance_run.
ZPOOL_STAND_IN = r'''#!PYTHON -IS
import json, os, signal, sys

args = sys.argv[1:]
with open(os.environ["STUB_ZPOOL_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
with open(os.environ["STUB_ZPOOL_SCENARIO"]) as f:
    scenario = json.load(f)
pools = {pool["name"]: pool for pool in scenario["pools"]}


def complain(line):
    print(line, file=sys.stderr)
    with open(os.environ["STUB_ZPOOL_STDERR"], "a") as f:
        f.write(line + "\n")


def refuse(message):
    complain(f"stand-in zpool: {message}")
    sys.exit(2)


def pool_named(name, query):
    if name not in pools:
        complain(f"cannot open '{name}': no such pool")
        sys.exit(1)
    if query in pools[name]["fails"]:
        complain(scenario["failure"])
        sys.exit(1)
    if query in pools[name]["killed"]:
        os.kill(os.getpid(), signal.SIGKILL)
    return pools[name]


if len(args) == 4 and args[:3] == ["list", "-H", "-o"]:
    if scenario["list_fails"]:
        complain(scenario["failure"])
        sys.exit(1)
    for pool in scenario["pools"]:
        row = []
        for column in args[3].split(","):
            if column in ("name", "health", "readonly"):
                row.append(pool[column])
            elif ":" in column:
                row.append(pool["properties"].get(column, "-"))
            else:
                refuse(f"no column {column} here")
        print("\t".join(row))
elif len(args) == 7 and args[:3] == ["get", "-H", "-o"] and args[6] == "all-vdevs":
    columns, properties = args[3].split(","), args[4].split(",")
    if not set(columns) <= {"name", "property", "value", "source"}:
        refuse(f"no column {args[3]} here")
    if not set(properties) <= {"trim_support", "state", "parent"}:
        refuse(f"no vdev property {args[4]} here")
    pool = pool_named(args[5], "get")
    # zpool asks each vdev first for the width of its name and of each column
    # without a fixed one, which the numeric state has, then for the values.
    asked = ["name"] + [name for name in properties if name != "state"] + properties
    for vdev in pool["vdevs"]:
        if "error" in vdev:
            for name in asked:
                complain(f"cannot get vdev property {name} from {vdev['name']} in {pool['name']}: {vdev['error']}")
            continue
        for name in properties:
            fields = {"name": vdev["name"], "property": name, "value": vdev[name], "source": "-"}
            print("\t".join(fields[column] for column in columns))
elif len(args) == 2 and args[0] == "status":
    pool = pool_named(args[1], "status")
    print(f"  pool: {pool['name']}\n state: {pool['health']}")
    for line in pool["scan"]:
        print(line)
    print("config:\n\n\tNAME        STATE     READ WRITE CKSUM")
    print(f"\t{pool['name']}  {pool['health']}       0     0     0")
    for vdev in pool["tree"]:
        print(f"\t  {vdev['name']}  {vdev['state']}       0     0     0")
    print("\nerrors: No known data errors")
else:
    refuse(f"unexpected arguments {args}")
'''

# The stand-in for systemctl: it logs its arguments and fails for the units
# named in STUB_SYSTEMCTL_FAILS, without a word, so that the only line naming
# such a unit is that of zpool-maintenance.
SYSTEMCTL_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

args = sys.argv[1:]
with open(os.environ["STUB_SYSTEMCTL_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
sys.exit(1 if set(args) & set(os.environ["STUB_SYSTEMCTL_FAILS"].split()) else 0)
'''


def zpool_drive(name, trim="on", state="ONLINE", error=None):
    """A drive, a leaf vdev, with its trim_support and its state, or with the ERROR that zpool reports for each of its properties instead."""
    drive = {"name": name, "trim_support": trim, "state": state}
    if error is not None:
        drive["error"] = error
    return drive


def zpool_pool(name, tree, health="ONLINE", readonly="off", properties=None, cache=(), spares=(), root_zap=True,
               scan=("  scan: none requested",), fails=(), killed=()):
    """A pool as the stand-in for zpool serves it.

    TREE is the vdev tree below the root: drives from zpool_drive() and inner
    vdevs as (name, children), such as ("mirror-0", [...]) or ("spare-0",
    [...]); a drive right in TREE stands for a single disk, a log, special
    or dedup vdev alike. CACHE and SPARES name the cache devices and the hot
    spares. «zpool get ... all-vdevs» goes through the root, the spares, the
    cache devices, then the tree, depth first (for_each_vdev_cb in
    libzutil). The root and an inner vdev have no trim_support, only a leaf
    has one, and a vdev of the tree has a parent, the pool's name right
    below the root, whereas the root has none; zpool prints "-" for a value
    that a vdev lacks.

    A vdev reports its properties only where it has a ZAP of its own
    (vdev_prop_get_objid in vdev.c). ZFS creates those for the vdevs of the
    tree (vdev_construct_zaps), and for the root only with
    feature@vdev_zaps_v2, which a pool created before OpenZFS 2.2 lacks until
    «zpool upgrade», as does one whose compatibility property leaves it out,
    such as grub2-2.12 for a boot pool (ROOT_ZAP false). So a cache device
    and a spare that has not stepped in for a drive have none. For such a
    vdev zpool prints no row; it writes "cannot get vdev property PROPERTY
    from VDEV in POOL: invalid argument for this pool operation" to stderr
    for each query it makes, first for the width of the columns, the name
    and each property but the numeric state, then for the value of each
    property, and still ends with 0. That is what zpool 2.4.4 writes when
    the kernel answers with EINVAL, as found by forcing that answer on
    lzc_get_vdev_prop with gdb. A spare that has stepped in is a leaf below
    spare-N, and zpool finds it there under its name also where it goes
    through the spares (zpool_find_vdev searches the tree first), so both of
    its rows hold the values of that leaf.

    SCAN holds the lines of «zpool status» between its state and its config:
    the reason, the scan, a removal and a RAID-Z expansion. FAILS names the
    queries that fail for this pool as a whole, "get" or "status", KILLED
    those during which zpool is killed without a word, as by the OOM killer,
    and PROPERTIES holds its user properties.
    """
    tree_vdevs = []

    def add(node, parent):
        if isinstance(node, tuple):
            inner, children = node
            tree_vdevs.append({"name": inner, "trim_support": "-", "state": "ONLINE", "parent": parent})
            for child in children:
                add(child, inner)
        else:
            tree_vdevs.append(dict(node, parent=parent))

    for node in tree:
        add(node, name)
    in_tree = {vdev["name"]: vdev for vdev in tree_vdevs}
    vdevs = [{"name": "root-0", "trim_support": "-", "state": "ONLINE", "parent": "-"} if root_zap
             else {"name": "root-0", "error": ZPOOL_NO_ZAP}]
    vdevs += [dict(in_tree[spare]) if spare in in_tree else {"name": spare, "error": ZPOOL_NO_ZAP}
              for spare in spares]
    vdevs += [{"name": device, "error": ZPOOL_NO_ZAP} for device in cache]
    vdevs += tree_vdevs
    return {"name": name, "health": health, "readonly": readonly, "properties": dict(properties or {}),
            "vdevs": vdevs, "tree": tree_vdevs, "scan": list(scan), "fails": list(fails), "killed": list(killed)}


def zpool_maintenance_run(workdir, args, pools, list_fails=False, failing_units=()):
    """Runs zpool-maintenance with ARGS against the stand-ins for zpool and systemctl, zpool holding POOLS.

    PATH holds the stand-ins and bash, which the #! line of the script looks
    for, and nothing else, so that the script can reach no other program;
    the environment holds nothing but what the stand-ins read. The stand-in
    for zpool serves POOLS, from zpool_pool(), to «zpool list -H -o COLUMNS»,
    «zpool get -H -o COLUMNS PROPERTIES POOL all-vdevs» and «zpool status
    POOL», in the formats of zpool 2.4. It fails «zpool list» where
    LIST_FAILS is set and a query of a pool where its FAILS names it, with
    the line ZPOOL_FAILURE and status 1, kills itself during a query that
    KILLED names, and refuses any other call with status 2, «zpool trim»
    among them. The stand-in for systemctl fails for the units in
    FAILING_UNITS. Both log every call.

    Returns the exit status, stderr, the lines of stdout and stderr together,
    which both go to the journal, the calls of each stand-in, as lists of
    arguments, and the lines that the stand-in for zpool wrote to stderr, or
    None if the run did not end within ZPOOL_MAINTENANCE_TIMEOUT seconds.
    """
    root = tempfile.mkdtemp(dir=workdir)
    bin_dir = os.path.join(root, "bin")
    os.mkdir(bin_dir)
    for name, source in (("zpool", ZPOOL_STAND_IN), ("systemctl", SYSTEMCTL_STAND_IN)):
        write_file(os.path.join(bin_dir, name), source.replace("PYTHON", sys.executable, 1))
        os.chmod(os.path.join(bin_dir, name), 0o755)
    os.symlink(shutil.which("bash"), os.path.join(bin_dir, "bash"))
    scenario = os.path.join(root, "scenario.json")
    write_file(scenario, json.dumps({"pools": list(pools), "list_fails": list_fails, "failure": ZPOOL_FAILURE}))
    logs = {name: os.path.join(root, f"{name}.log") for name in ("zpool", "zpool-stderr", "systemctl")}
    env = {"PATH": bin_dir, "STUB_ZPOOL_SCENARIO": scenario, "STUB_ZPOOL_LOG": logs["zpool"],
           "STUB_ZPOOL_STDERR": logs["zpool-stderr"], "STUB_SYSTEMCTL_LOG": logs["systemctl"],
           "STUB_SYSTEMCTL_FAILS": " ".join(failing_units)}
    try:
        res = subprocess.run([repo_path(ZPOOL_MAINTENANCE)] + list(args), env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=ZPOOL_MAINTENANCE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    return {
        "status": res.returncode,
        "stderr": res.stderr,
        "lines": res.stdout.splitlines() + res.stderr.splitlines(),
        "zpool": [json.loads(line) for line in read_lines(logs["zpool"])],
        "zpool_stderr": read_lines(logs["zpool-stderr"]),
        "systemctl": [json.loads(line) for line in read_lines(logs["systemctl"])],
    }


def zpool_query(call):
    """Whether CALL, the arguments of a call of zpool, is one of the three queries that zpool-maintenance makes."""
    return ((len(call) == 4 and call[:3] == ["list", "-H", "-o"])
            or (len(call) == 7 and call[:3] == ["get", "-H", "-o"] and call[6] == "all-vdevs")
            or (len(call) == 2 and call[0] == "status"))


def zpool_queries_naming(run, pools):
    """The calls of zpool in RUN that ask about one of POOLS by its name, which «zpool list» does not."""
    return [call for call in run["zpool"] if any(pool in call[1:] for pool in pools)]


def expect_zpool_run(label, run, op, started, out_errors, status=0, named=None):
    """Compares RUN, a run of «zpool-maintenance OP», with what LABEL expects.

    STARTED are the pools for which the run calls systemctl, each as
    «systemctl start --no-block zfs-OP@POOL.service» with the pool's name in
    the unit name as it stands; systemctl takes --no-block wherever it stands
    among the words. NAMED maps a pool to the words that the one line of
    the run naming it has to hold. STATUS is the exit status, and where it
    is 0, the run writes nothing to stderr. Every line that the stand-in for
    zpool writes to stderr reaches the journal, in its order, except those
    for a vdev without a ZAP of its own, none of which may: the one is what
    zpool has to say about a failure, the other tells of none (see
    zpool_pool). A call of zpool other than the queries of the script, such
    as a «zpool trim» of its own, is a fault: the work belongs to the units
    of zfs-utils.
    """
    if run is None:
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: did not end within {ZPOOL_MAINTENANCE_TIMEOUT} s.")
        return
    prefix, suffix = f"zfs-{op}@", ".service"
    units, odd = [], []
    for call in run["systemctl"]:
        words = [word for word in call if not word.startswith("-")]
        if ({word for word in call if word.startswith("-")} == {"--no-block"} and len(words) == 2
                and words[0] == "start" and words[1].startswith(prefix) and words[1].endswith(suffix)):
            units.append(words[1][len(prefix):-len(suffix)])
        else:
            odd.append(call)
    if odd:
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: called systemctl as {odd!r}; expected nothing but "
                          f"«systemctl start --no-block {prefix}POOL{suffix}».")
    if sorted(units) != sorted(started):
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: started the units of {sorted(units)!r}; expected "
                          f"those of {sorted(started)!r}.")
    if run["status"] != status:
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: exit status {run['status']}, expected {status}; it "
                          f"printed {run['lines']!r}.")
    elif status == 0 and run["stderr"]:
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: wrote {run['stderr']!r} to stderr, although nothing "
                          f"failed.")
    journal = run["stderr"].splitlines()
    no_zap = [line for line in run["zpool_stderr"] if line.endswith(f": {ZPOOL_NO_ZAP}")]
    leaked = sorted({line for line in no_zap if line in journal})
    if leaked:
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: passed on {leaked!r}, which zpool writes for a vdev "
                          f"without a ZAP of its own and which tells of no failure.")
    said = [line for line in run["zpool_stderr"] if line not in no_zap]
    remaining = iter(journal)
    if not all(line in remaining for line in said):
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: did not pass on what zpool wrote to stderr, {said!r}, "
                          f"in its order; it wrote {journal!r}.")
    for pool, words in (named or {}).items():
        naming = [line for line in run["lines"] if pool in line]
        if len(naming) != 1 or not all(word in naming[0] for word in words):
            out_errors.append(f"❌ zpool-maintenance {op}, {label}: names pool {pool} in {naming!r}; expected one "
                              f"line holding {words!r}.")
    stray = [call for call in run["zpool"] if not zpool_query(call)]
    if stray:
        out_errors.append(f"❌ zpool-maintenance {op}, {label}: called zpool as {stray!r}; it is to do nothing but "
                          f"ask, and leave the work to the units of zfs-utils.")


def check_zpool_maintenance_every_pool(workdir, out_errors):
    """Every imported pool gets its unit of zfs-utils, started without waiting for it, under its own name.

    enable-zfs-trim and enable-zfs-scrub used to enable the timers of
    zfs-utils for ditana-root alone, at the installation: a second SSD, the
    pool of a data disk imported again after a reinstallation, or a USB disk
    with cachefile=none got neither a trim nor a scrub, and nothing showed
    it. The script asks «zpool list» when it runs, so it covers whatever is
    imported then, and it starts the units with --no-block, so that the pools
    run at the same time. A unit hands its instance name to zpool as it
    stands (%i): a dash, a dot, a colon or an underscore, which ZFS allows in
    a pool name and a unit name can hold, goes in unescaped, whereas
    systemd-escape would turn the dash into \\x2d, and zpool would look for a
    pool of that name.
    """
    names = ["ditana-root", "data.2", "usb:backup_1"]
    pools = [zpool_pool(name, [zpool_drive(f"nvme-{number}")]) for number, name in enumerate(names)]
    for op, _, _ in ZPOOL_OPERATIONS:
        expect_zpool_run("three pools", zpool_maintenance_run(workdir, [op], pools), op, names, out_errors)


def check_zpool_maintenance_without_pools(workdir, out_errors):
    """With no pool imported, the script starts nothing and ends with 0, without a word on stderr.

    A pool that is not imported when the timer fires, such as one on a USB
    disk that is not attached, is no failure: the script never learns of
    it, and where there is no pool at all, there is nothing to report.
    """
    for op, _, _ in ZPOOL_OPERATIONS:
        expect_zpool_run("no pool", zpool_maintenance_run(workdir, [op], []), op, [], out_errors)


def check_zpool_maintenance_opt_out(workdir, out_errors):
    """A pool whose org.ditana:trim or org.ditana:scrub is off is left out of that operation alone, with a line naming the property.

    The pool leaves itself out with «zpool set org.ditana:trim=off POOL», as
    the long-description of each setting explains: the property is stored
    in the pool, so the choice goes with the pool into a reinstallation and
    to another machine, where a choice in the installer or a file in /etc
    would be lost. Only the value off counts, as the long-description says:
    on, false and a property that is not set ("-") leave the pool in, and
    the property of the other operation does not count.
    """
    pools = [
        zpool_pool("alpha", [zpool_drive("nvme-a")], properties={"org.ditana:trim": "off"}),
        zpool_pool("bravo", [zpool_drive("nvme-b")], properties={"org.ditana:scrub": "off"}),
        zpool_pool("charlie", [zpool_drive("nvme-c")], properties={"org.ditana:trim": "on",
                                                                    "org.ditana:scrub": "false"}),
        zpool_pool("delta", [zpool_drive("nvme-d")]),
    ]
    for op, out, kept in (("trim", "alpha", ["bravo", "charlie", "delta"]),
                          ("scrub", "bravo", ["alpha", "charlie", "delta"])):
        expect_zpool_run(f"{out} with org.ditana:{op}=off", zpool_maintenance_run(workdir, [op], pools), op, kept,
                         out_errors, named={out: [f"org.ditana:{op}"]})


def check_zpool_maintenance_unusable_pools(workdir, out_errors):
    """A pool that is neither ONLINE nor DEGRADED, or imported read-only, is left out with a line and asked nothing more; a DEGRADED one goes through.

    ZFS refuses trim, scrub and wait on a pool whose I/O is suspended, as
    after its USB disk was pulled without «zpool export», and on a pool
    imported read-only (POOL_CHECK_SUSPENDED and POOL_CHECK_READONLY in
    zfs_ioctl.c): its unit would stand as failed at every run. Such a pool
    is asked nothing after «zpool list»: whatever zpool could tell about its
    drives or its scans, the pool would stay out, so the one line naming the
    reason is all the run has to say about it, and no query about it can
    fail the run. A DEGRADED pool goes through: a scrub shows what is
    damaged there, and what a trim covers there is up to
    check_zpool_trim_drives.
    """
    pools = [
        zpool_pool("echo", [zpool_drive("usb-e")], health="SUSPENDED"),
        zpool_pool("foxtrot", [zpool_drive("usb-f")], health="FAULTED"),
        zpool_pool("golf", [zpool_drive("usb-g")], health="UNAVAIL"),
        zpool_pool("hotel", [zpool_drive("nvme-h")], readonly="on"),
        zpool_pool("india", [("mirror-0", [zpool_drive("nvme-i1"), zpool_drive("nvme-i2", state="DEGRADED")])],
                   health="DEGRADED"),
    ]
    named = {"echo": ["SUSPENDED"], "foxtrot": ["FAULTED"], "golf": ["UNAVAIL"], "hotel": ["read-only"]}
    for op, _, _ in ZPOOL_OPERATIONS:
        run = zpool_maintenance_run(workdir, [op], pools)
        expect_zpool_run("pools that ZFS cannot work on", run, op, ["india"], out_errors, named=named)
        asked = [] if run is None else zpool_queries_naming(run, named)
        if asked:
            out_errors.append(f"❌ zpool-maintenance {op}: asked zpool {asked!r} about a pool that it leaves out "
                              f"for its health or because it is read-only.")


def check_zpool_trim_drives(workdir, out_errors):
    """A trim leaves out a pool in which a drive that «zpool trim POOL» covers lacks TRIM or cannot be written, with a line naming each such drive once and no other; what zpool writes about vdevs without a ZAP stays out of the journal.

    «zpool trim POOL» covers every leaf of the vdev tree
    (zpool_collect_leaves in libzfs): the drives of log, special and dedup
    vdevs, and a hot spare that has stepped in for a drive, which is a leaf
    below spare-N, but no cache device and no spare that has not stepped
    in. The kernel refuses to trim a drive that it cannot write to, OFFLINE,
    FAULTED, UNAVAIL or REMOVED (spa_vdev_trim_impl), and since OpenZFS 2.4
    the command fails as well on a drive without TRIM, even where the other
    drives have it (openzfs/zfs#18181): a hard disk, an SSD behind a USB
    adapter that does not pass TRIM on, or a virtual disk without discard,
    also where such a drive has stepped in as a spare for an SSD.
    zfs-trim@POOL.service would then stand as failed every week. A drive
    that ZFS no longer reaches keeps the trim_support it had when it was
    opened, so its state counts rather than its trim_support. A drive that
    is DEGRADED from too many errors can still be written to and is
    trimmed, and an inner vdev, which has no trim_support, counts for
    nothing. zpool lists a spare that has stepped in twice, as a spare and
    as a leaf, and the line names it once.

    zpool lists no values for a cache device, a spare that has not stepped
    in and the root of a pool without feature@vdev_zaps_v2, which have no
    ZAP (see zpool_pool), but writes a line to stderr for each property it
    asks of them, and still ends with 0. Such a pool is trimmed like any
    other, and none of those lines may reach the journal: a pool with an
    L2ARC or a spare would leave half a dozen of them per device at every
    run, among the lines that the long-description points to for the
    reasons a pool is left out.
    """
    pools = [
        zpool_pool("juliett", [zpool_drive("nvme-j")]),
        zpool_pool("kilo", [zpool_drive("ata-hdd-k", trim="off")]),
        zpool_pool("lima", [("mirror-0", [zpool_drive("ata-hdd-l1", trim="off"), zpool_drive("ata-hdd-l2", trim="off")]),
                            zpool_drive("nvme-log-l")]),
        zpool_pool("mike", [("mirror-0", [zpool_drive("nvme-m1"), zpool_drive("nvme-m2", state="UNAVAIL")])],
                   health="DEGRADED"),
        zpool_pool("november", [("mirror-0", [zpool_drive("nvme-n1"), zpool_drive("nvme-n2", state="OFFLINE")])],
                   health="DEGRADED"),
        zpool_pool("oscar", [("raidz1-0", [zpool_drive("nvme-o1"), zpool_drive("nvme-o2", state="FAULTED"),
                                           zpool_drive("nvme-o3", state="REMOVED")])], health="DEGRADED"),
        zpool_pool("papa", [("mirror-0", [zpool_drive("nvme-p1"), zpool_drive("nvme-p2", state="DEGRADED")])],
                   health="DEGRADED"),
        zpool_pool("quebec", [zpool_drive("nvme-q")], cache=["usb-stick-q"], spares=["ata-spare-q"]),
        zpool_pool("romeo", [("raidz1-0", [zpool_drive("nvme-r1"), zpool_drive("nvme-r2"), zpool_drive("nvme-r3")])]),
        # A hard disk that has stepped in for a DEGRADED SSD, and an SSD that has.
        zpool_pool("sigma", [("mirror-0", [zpool_drive("nvme-sigma1"),
                                           ("spare-0", [zpool_drive("nvme-sigma2", state="DEGRADED"),
                                                        zpool_drive("ata-hdd-sigma", trim="off")])])],
                   health="DEGRADED", spares=["ata-hdd-sigma"]),
        zpool_pool("theta", [("mirror-0", [zpool_drive("nvme-theta1"),
                                           ("spare-0", [zpool_drive("nvme-theta2", state="DEGRADED"),
                                                        zpool_drive("nvme-theta-spare")])])],
                   health="DEGRADED", spares=["nvme-theta-spare"]),
        zpool_pool("kappa", [zpool_drive("nvme-kappa")], root_zap=False),
    ]
    named = {
        "kilo": (["ata-hdd-k", "TRIM"], []),
        "lima": (["ata-hdd-l1", "ata-hdd-l2", "TRIM"], ["nvme-log-l"]),
        "mike": (["nvme-m2", "UNAVAIL"], ["nvme-m1"]),
        "november": (["nvme-n2", "OFFLINE"], ["nvme-n1"]),
        "oscar": (["nvme-o2", "FAULTED", "nvme-o3", "REMOVED"], ["nvme-o1"]),
        "sigma": (["ata-hdd-sigma", "TRIM"], ["nvme-sigma1", "nvme-sigma2"]),
    }
    run = zpool_maintenance_run(workdir, ["trim"], pools)
    expect_zpool_run("drives", run, "trim", ["juliett", "kappa", "papa", "quebec", "romeo", "theta"], out_errors,
                     named={pool: words for pool, (words, _) in named.items()})
    for pool, (_, fine) in named.items():
        for line in [] if run is None else [line for line in run["lines"] if pool in line]:
            if any(drive in line for drive in fine):
                out_errors.append(f"❌ zpool-maintenance trim names a drive that can be trimmed in its line "
                                  f"about pool {pool}: {line!r}.")
            if pool == "sigma" and line.count("ata-hdd-sigma") != 1:
                out_errors.append(f"❌ zpool-maintenance trim does not name the spare that has stepped in exactly "
                                  f"once, although zpool lists it twice: {line!r}.")


def check_zpool_trim_removal_expansion(workdir, out_errors):
    """A trim leaves out a pool from which «zpool remove» evacuates a vdev, or whose RAID-Z vdev is being expanded, with a line; a removal that is done or canceled and an expansion that is done hold nothing up, and a scrub goes on beside both.

    Until the removal or the expansion is done, the kernel refuses to trim
    the drives below that vdev (EBUSY in spa_vdev_trim_impl), «zpool trim
    POOL» fails, and zfs-trim@POOL.service would stand as failed. «zpool
    status» shows the one as "Evacuation of VDEV in progress since" and the
    other as "expansion of VDEV in progress since", also while the expansion
    waits for a resilver, which is still an expansion in progress. A scrub
    runs during both, so they do not hold it up.
    """
    drives = [zpool_drive("nvme-1"), zpool_drive("nvme-2")]
    raidz = [("raidz1-0", [zpool_drive(f"nvme-{number}") for number in range(1, 5)])]
    pools = [
        zpool_pool("lambda", drives, scan=(
            "  scan: none requested",
            "remove: Evacuation of /dev/disk/by-id/nvme-2-part1 in progress since Sun Dec  6 10:00:00 2026",
            "\t12.0G copied out of 100G at 50.0M/s, 12.00% done, 0h29m to go")),
        zpool_pool("mu", raidz, scan=(
            "  scan: none requested",
            "expand: expansion of raidz1-0 in progress since Sun Dec  6 10:00:00 2026",
            "\t1.20T / 2.40T copied at 100M/s, 50.00% done, 03:20:00 to go")),
        zpool_pool("nu", raidz, scan=(
            "  scan: none requested",
            "expand: expansion of raidz1-0 in progress since Sun Dec  6 10:00:00 2026",
            "\t1.20T / 2.40T copied at 100M/s, 50.00% done, paused for resilver or clear")),
        zpool_pool("xi", drives, scan=(
            "  scan: none requested",
            "remove: Removal of vdev 1 copied 100G in 0h32m, completed on Sun Dec  6 10:32:00 2026",
            "\t1.23M memory used for removed device mappings")),
        zpool_pool("omicron", drives, scan=(
            "  scan: none requested",
            "remove: Removal of /dev/disk/by-id/nvme-2-part1 canceled on Sun Dec  6 10:10:00 2026")),
        zpool_pool("pi", raidz, scan=(
            "  scan: none requested",
            "expand: expanded raidz1-0 copied 2.40T in 06:40:00, on Sun Dec  6 16:40:00 2026")),
    ]
    expect_zpool_run("removal and expansion", zpool_maintenance_run(workdir, ["trim"], pools), "trim",
                     ["omicron", "pi", "xi"], out_errors,
                     named={"lambda": ["removed"], "mu": ["expanded"], "nu": ["expanded"]})
    expect_zpool_run("removal and expansion", zpool_maintenance_run(workdir, ["scrub"], pools), "scrub",
                     [pool["name"] for pool in pools], out_errors)


# What «zpool status» shows while a resilver runs, and while a sequential
# rebuild of mirror-0 runs.
ZPOOL_STATUS_RESILVERING = (
    "status: One or more devices is currently being resilvered.  The pool will",
    "\tcontinue to function, possibly in a degraded state.",
    "action: Wait for the resilver to complete.",
)
ZPOOL_STATUS_PROGRESS = (
    "\t1.20T / 1.62T scanned at 1.10G/s, 900G / 1.62T issued at 800M/s",
    "\t450G resilvered, 55.43% done, 00:15:00 to go",
)


def check_zpool_scrub_scans(workdir, out_errors):
    """A scrub leaves out a pool on which a resilver, a rebuild or an error scrub is in progress, with a line; no other scan holds it up, and a trim goes on beside them.

    ZFS refuses to start a scrub while a resilver or a sequential rebuild
    runs, and while an error scrub («zpool scrub -e») runs or is paused
    (EBUSY from dsl_scan_setup_check in dsl_scan.c). zfs-scrub@POOL.service
    would stand as failed then, except during an error scrub that runs: it
    takes the "error scrub in progress" there for a scrub, waits for it with
    «zpool wait -t scrub», which does not count an error scrub and returns
    at once, and ends without a scrub. «zpool status» shows a healing
    resilver as "resilver in progress since", a sequential rebuild of a vdev
    as "resilver (VDEV) in progress since", and an error scrub as "error
    scrub in progress since" or, paused, "error scrub paused since". A
    finished resilver or rebuild ("resilvered"), an error scrub that is done
    or canceled, and a scrub that is running or paused hold nothing up: the
    unit of zfs-utils waits for a running scrub and resumes a paused one,
    which is how a scrub paused at shutdown goes on with the next run. A
    trim runs beside all of them, and a scrub does not ask whether the
    drives support TRIM: a hard disk is scrubbed like any other.
    """
    mirror = [("mirror-0", [zpool_drive("nvme-s1"), zpool_drive("nvme-s2")])]
    pools = [
        zpool_pool("sierra", mirror, scan=ZPOOL_STATUS_RESILVERING
                   + ("  scan: resilver in progress since Sun Dec  6 10:00:00 2026",) + ZPOOL_STATUS_PROGRESS),
        zpool_pool("tango", mirror, scan=ZPOOL_STATUS_RESILVERING
                   + ("  scan: resilver (mirror-0) in progress since Sun Dec  6 10:00:00 2026",)
                   + ZPOOL_STATUS_PROGRESS),
        zpool_pool("uniform", mirror,
                   scan=("  scan: resilvered 450G in 00:30:00 with 0 errors on Sun Dec  6 10:30:00 2026",)),
        zpool_pool("victor", mirror,
                   scan=("  scan: resilvered (mirror-0) 450G in 00:30:00 with 0 errors on Sun Dec  6 10:30:00 2026",)),
        zpool_pool("whiskey", mirror, scan=("  scan: scrub in progress since Tue Dec  1 00:29:25 2026",
                                            "\t900G / 1.62T scanned at 1.10G/s, 450G / 1.62T issued at 800M/s",
                                            "\t0B repaired, 27.71% done, 00:25:00 to go")),
        zpool_pool("xray", mirror, scan=("  scan: scrub paused since Tue Dec  1 00:40:00 2026",
                                         "\tscrub started on Tue Dec  1 00:29:25 2026",
                                         "\t900G / 1.62T scanned, 450G / 1.62T issued",
                                         "\t0B repaired, 27.71% done")),
        zpool_pool("yankee", [zpool_drive("ata-hdd-y", trim="off")]),
        zpool_pool("zeta", mirror, scan=(" scrub: error scrub in progress since Sun Dec  6 10:00:00 2026",
                                         "\t25.00% done, issued I/O for 3 error blocks")),
        zpool_pool("phi", mirror, scan=(" scrub: error scrub paused since Sun Dec  6 10:00:02 2026",
                                        "\terror scrub started on Sun Dec  6 10:00:00 2026",
                                        "\t25.00% done, issued I/O for 3 error blocks")),
        zpool_pool("iota", mirror,
                   scan=(" scrub: scrubbed 12 error blocks in 0 days 00:00:05 on Sun Dec  6 10:00:05 2026",)),
        zpool_pool("rho", mirror, scan=(" scrub: error scrub canceled on Sun Dec  6 10:00:03 2026",)),
    ]
    expect_zpool_run("scans", zpool_maintenance_run(workdir, ["scrub"], pools), "scrub",
                     ["iota", "rho", "uniform", "victor", "whiskey", "xray", "yankee"], out_errors,
                     named={"sierra": ["resilver"], "tango": ["resilver"], "zeta": ["error scrub"],
                            "phi": ["error scrub"]})
    busy = [pool for pool in pools if pool["name"] in ("sierra", "tango", "zeta", "phi")]
    expect_zpool_run("resilver, rebuild and error scrub", zpool_maintenance_run(workdir, ["trim"], busy), "trim",
                     [pool["name"] for pool in busy], out_errors)


def check_zpool_maintenance_unit_names(workdir, out_errors):
    """A pool whose name holds a blank ends the script with 1 and a line naming it, after the units of the other pools; org.ditana:trim=off keeps it out.

    ZFS allows a blank in a pool name. zfs-trim@.service and
    zfs-scrub@.service take the pool from their instance name, which cannot
    hold a blank: systemctl would escape it to \\x20 and start a unit that
    asks zpool for a pool of that name. So the script names the pool and
    fails, so that «systemctl --failed» shows it, and the line names the
    property that keeps such a pool out, which ends the failure.
    """
    for op, _, _ in ZPOOL_OPERATIONS:
        other = zpool_pool("zulu-two", [zpool_drive("nvme-z2")])
        blank = zpool_pool("zulu one", [zpool_drive("nvme-z1")])
        expect_zpool_run("a blank in a pool name", zpool_maintenance_run(workdir, [op], [blank, other]), op,
                         ["zulu-two"], out_errors, status=1, named={"zulu one": [f"org.ditana:{op}=off"]})
        blank = zpool_pool("zulu one", [zpool_drive("nvme-z1")], properties={f"org.ditana:{op}": "off"})
        expect_zpool_run("a blank in a pool name that is left out", zpool_maintenance_run(workdir, [op], [blank, other]),
                         op, ["zulu-two"], out_errors, named={"zulu one": [f"org.ditana:{op}"]})


def check_zpool_maintenance_failures(workdir, out_errors):
    """Where a query of zpool or systemctl fails, the script still starts the units of all other pools, then ends with 1, with what zpool wrote and a line of its own naming the pool.

    The failure shows in «systemctl --failed» as ditana-zfs-trim.service or
    ditana-zfs-scrub.service, while one pool that cannot be handled holds up
    no other. A pool whose drives or scans zpool cannot report is not
    started, since its unit could fail as well, also where zpool says
    nothing about it, as when it is killed. «zpool get ... all-vdevs»
    ends with 0 even where it cannot get the values of a vdev, as for a
    drive that is detached while zpool asks about it, which the kernel then
    no longer finds: zpool writes a line for each property instead, and such
    a line, unlike the one for a vdev without a ZAP (see
    check_zpool_trim_drives), is a failure, which leaving out those lines
    must not swallow. Without «zpool list» there is no pool to start, and
    the line of the script says so beside the one from zpool.
    """
    pools = [zpool_pool(name, [zpool_drive(f"nvme-{name}")]) for name in ("amber", "brass", "coral")]
    for op, _, _ in ZPOOL_OPERATIONS:
        expect_zpool_run("systemctl fails for one unit",
                         zpool_maintenance_run(workdir, [op], pools, failing_units=[f"zfs-{op}@brass.service"]),
                         op, ["amber", "brass", "coral"], out_errors, status=1, named={"brass": []})
        for query in ("get", "status") if op == "trim" else ("status",):
            for how, label in (("fails", "fails"), ("killed", "is killed")):
                failing = [dict(pool, **{how: [query]}) if pool["name"] == "brass" else pool for pool in pools]
                expect_zpool_run(f"zpool {query} {label} for one pool", zpool_maintenance_run(workdir, [op], failing),
                                 op, ["amber", "coral"], out_errors, status=1, named={"brass": []})
        run = zpool_maintenance_run(workdir, [op], pools, list_fails=True)
        expect_zpool_run("zpool list fails", run, op, [], out_errors, status=1)
        if run is not None and not [line for line in run["stderr"].splitlines() if line != ZPOOL_FAILURE]:
            out_errors.append(f"❌ zpool-maintenance {op}: wrote no line of its own to stderr when «zpool list» "
                              f"failed, but {run['stderr']!r}.")
    pools = [
        zpool_pool("amber", [zpool_drive("nvme-amber")]),
        zpool_pool("brass", [("mirror-0", [zpool_drive("nvme-brass1"),
                                           zpool_drive("nvme-brass2", error=ZPOOL_NO_SUCH_VDEV)])]),
        zpool_pool("coral", [zpool_drive("nvme-coral")], cache=["usb-stick-coral"]),
    ]
    run = zpool_maintenance_run(workdir, ["trim"], pools)
    expect_zpool_run("zpool get cannot get the values of a drive", run, "trim", ["amber", "coral"], out_errors,
                     status=1)
    own = [] if run is None else [line for line in run["lines"]
                                  if "brass" in line and line not in run["zpool_stderr"]]
    if run is not None and len(own) != 1:
        out_errors.append(f"❌ zpool-maintenance trim names pool brass, whose drive zpool could not get the values "
                          f"of, in {own!r} besides the lines from zpool; expected one line.")


def check_zpool_maintenance_arguments(workdir, out_errors):
    """Anything but exactly one of trim and scrub ends the script with 2 and its usage, before it asks zpool anything.

    Each service passes its operation as the only argument. A service that
    passed it wrong, or none, would otherwise do something other than its
    name says, or nothing at all, and pass.
    """
    pools = [zpool_pool("amber", [zpool_drive("nvme-amber")])]
    for args in ([], [""], ["Trim"], ["--trim"], ["trim", "scrub"], ["scrub", "scrub"]):
        run = zpool_maintenance_run(workdir, args, pools)
        if run is None or run["status"] != 2 or run["zpool"] or run["systemctl"] or "usage:" not in run["stderr"]:
            out_errors.append(f"❌ zpool-maintenance {shlex.join(args)}: expected exit status 2, the usage and no call "
                              f"of zpool or systemctl, got {run!r}.")


def unit_file_entries(path):
    """The entries of the systemd unit file at PATH as {section: {key: [values]}}, without comments and blank lines.

    A value that goes on in the next line after a backslash is not joined
    with it; the unit files of Ditana have none.
    """
    entries, section = {}, None
    with open(path) as f:
        for raw in f:
            line = raw.strip()
            if not line or line[0] in "#;":
                continue
            if line.startswith("[") and line.endswith("]"):
                section = entries.setdefault(line[1:-1], {})
            elif "=" in line and section is not None:
                key, value = line.split("=", 1)
                section.setdefault(key.strip(), []).append(value.strip())
    return entries


# The seconds that each unit of a systemd time span stands for (systemd.time(7)).
SYSTEMD_TIME_UNITS = {
    **dict.fromkeys(("us", "usec", "µs", "μs"), 1e-6),
    **dict.fromkeys(("ms", "msec"), 1e-3),
    **dict.fromkeys(("", "s", "sec", "second", "seconds"), 1),
    **dict.fromkeys(("m", "min", "minute", "minutes"), 60),
    **dict.fromkeys(("h", "hr", "hour", "hours"), 3600),
    **dict.fromkeys(("d", "day", "days"), 86400),
    **dict.fromkeys(("w", "week", "weeks"), 7 * 86400),
    **dict.fromkeys(("M", "month", "months"), 2629800),
    **dict.fromkeys(("y", "year", "years"), 31557600),
}

# The shortest time between two runs of a timer with OnCalendar= weekly or
# monthly: a week, and February.
ZPOOL_TIMER_PERIODS = {"weekly": 7 * 86400, "monthly": 28 * 86400}


def systemd_seconds(span):
    """The seconds that the systemd time span SPAN stands for, such as 900 for "15min" or "14min 60s", inf for "infinity", or None where it does not parse."""
    rest = span.strip()
    if rest == "infinity":
        return float("inf")
    total = None
    while rest:
        match = re.match(r"(\d+(?:\.\d+)?)\s*([^\d\s.]*)\s*", rest)
        if match is None or match.group(2) not in SYSTEMD_TIME_UNITS:
            return None
        total = (total or 0) + float(match.group(1)) * SYSTEMD_TIME_UNITS[match.group(2)]
        rest = rest[match.end():]
    return total


def check_zpool_maintenance_units(out_errors):
    """Each timer catches up a missed run after boot and starts the service of its name, which runs the script only on AC power, after the pools are imported, and ends a run that hangs before the timer fires again.

    Before, zfs-trim-weekly@.timer and zfs-scrub-monthly@.timer of zfs-utils
    did this for ditana-root, and the long-descriptions still promise it:
    Persistent=true starts a run missed while the computer was off after the
    next boot, up to an hour later, since RandomizedDelaySec=1h delays such
    a run as well (systemd.timer(5)), and ConditionACPower=true skips a run
    that falls due on battery power, as zfs-trim@.service and
    zfs-scrub@.service do for each pool. The service orders itself after
    zfs.target and requires it, as those units do, so that the run caught up
    at boot finds the pools imported. WantedBy=timers.target is what lets
    the chroot-script enable a timer.

    A service of Type=oneshot has no start timeout unless it sets one
    (systemd.service(5)). A run that hangs in a zpool query would stay
    activating until the next boot, every later trigger of the timer would
    merge into it, and no pool would get its trim or scrub any more, with
    nothing in «systemctl --failed». TimeoutStartSec= ends such a run as
    failed before the timer fires again, which it may do a week or a month
    after the run started, less the random delay; 0 and infinity both mean
    no timeout at all.
    """
    for op, _, calendar in ZPOOL_OPERATIONS:
        timer_path, service_path = (f"/etc/systemd/system/ditana-zfs-{op}.{kind}" for kind in ("timer", "service"))
        if not os.path.isfile(repo_path(timer_path)) or not os.path.isfile(repo_path(service_path)):
            out_errors.append(f"❌ folders/ holds no {timer_path} or no {service_path}.")
            continue
        entries = {timer_path: unit_file_entries(repo_path(timer_path)),
                   service_path: unit_file_entries(repo_path(service_path))}
        service_name = os.path.basename(service_path)
        # The values a key must have, and the units a key that lists units must name among others.
        values = [
            (timer_path, "Timer", "OnCalendar", [calendar]),
            (timer_path, "Timer", "Persistent", ["true"]),
            (service_path, "Unit", "ConditionACPower", ["true"]),
            (service_path, "Service", "ExecStart", [f"{ZPOOL_MAINTENANCE} {op}"]),
        ]
        listed = [
            (timer_path, "Install", "WantedBy", "timers.target"),
            (service_path, "Unit", "Requires", "zfs.target"),
            (service_path, "Unit", "After", "zfs.target"),
        ]
        for path, section, key, expected in values:
            got = entries[path].get(section, {}).get(key)
            if got != expected:
                out_errors.append(f"❌ {path} has {key}={got!r} in [{section}]; expected {expected[0]}.")
        for path, section, key, unit in listed:
            got = entries[path].get(section, {}).get(key, [])
            if unit not in [word for value in got for word in value.split()]:
                out_errors.append(f"❌ {path} does not name {unit} in {key}= in [{section}], but {got!r}.")
        target = entries[timer_path].get("Timer", {}).get("Unit", [service_name])
        if target != [service_name]:
            out_errors.append(f"❌ {timer_path} starts {target!r}; expected {service_name}, which runs the script.")
        timeout = entries[service_path].get("Service", {}).get("TimeoutStartSec", [None])[-1]
        seconds = None if timeout is None else systemd_seconds(timeout)
        delay = systemd_seconds(entries[timer_path].get("Timer", {}).get("RandomizedDelaySec", ["0"])[-1]) or 0
        if seconds is None or not 0 < seconds < ZPOOL_TIMER_PERIODS[calendar] - delay:
            out_errors.append(f"❌ {service_path} has TimeoutStartSec={timeout!r} in [Service]; expected a time span "
                              f"that ends a run hanging in a zpool query as failed before {timer_path} fires again, "
                              f"at the earliest {ZPOOL_TIMER_PERIODS[calendar] - delay:.0f} s after it started.")


def check_zpool_maintenance_settings(all_settings, out_errors):
    """enable-zfs-trim and enable-zfs-scrub ship their timer, its service and the script and enable the timer; no setting enables a unit of zfs-utils for a single pool; the trim stays off by default in a virtual machine.

    The script reaches ditana-root as it reaches every other pool. A
    zfs-trim-weekly@ditana-root.timer enabled beside it, as the setting
    enabled it before, would trim that pool twice a week. In a virtual
    machine the trim is off by default, as the long-description says,
    because many virtual disks do not support TRIM.
    """
    by_name = {s.get('name'): s for s in all_settings}
    for op, name, _ in ZPOOL_OPERATIONS:
        setting = by_name.get(name)
        if setting is None:
            out_errors.append(f"❌ No setting is named {name}, which enables the {op} of every imported ZFS pool.")
            continue
        wanted = [f"/etc/systemd/system/ditana-zfs-{op}.timer", f"/etc/systemd/system/ditana-zfs-{op}.service",
                  ZPOOL_MAINTENANCE]
        missing = [path for path in wanted if path not in setting.get('files', [])]
        if missing:
            out_errors.append(f"❌ Setting '{name}' does not ship {', '.join(missing)}.")
        if f"systemctl enable ditana-zfs-{op}.timer" not in setting.get('chroot-script', []):
            out_errors.append(f"❌ Setting '{name}' does not enable ditana-zfs-{op}.timer in its chroot-script.")
    for s in all_settings:
        for field in INTERP_LIST_FIELDS:
            for line in s.get(field, []):
                if ZPOOL_UNIT_OF_ONE_POOL_RE.search(line):
                    out_errors.append(f"❌ Setting '{s.get('name')}' names a unit of zfs-utils for a single pool in "
                                      f"its {field}: {line!r}. zpool-maintenance reaches every imported pool, so "
                                      f"such a pool would be trimmed or scrubbed twice.")
    default = by_name.get("enable-zfs-trim", {}).get('default-value')
    conjuncts = [part.strip() for part in default[1:-1].split(" AND ")] if is_backtick_code(default) else []
    if "NOT virtual-environment" not in conjuncts:
        out_errors.append(f"❌ Setting 'enable-zfs-trim' has the default-value {default!r}, which does not keep the "
                          f"trim off in a virtual machine: expected NOT virtual-environment among the terms joined "
                          f"by AND.")


def check_zpool_maintenance(out_errors):
    with tempfile.TemporaryDirectory() as workdir:
        check_zpool_maintenance_every_pool(workdir, out_errors)
        check_zpool_maintenance_without_pools(workdir, out_errors)
        check_zpool_maintenance_opt_out(workdir, out_errors)
        check_zpool_maintenance_unusable_pools(workdir, out_errors)
        check_zpool_trim_drives(workdir, out_errors)
        check_zpool_trim_removal_expansion(workdir, out_errors)
        check_zpool_scrub_scans(workdir, out_errors)
        check_zpool_maintenance_unit_names(workdir, out_errors)
        check_zpool_maintenance_failures(workdir, out_errors)
        check_zpool_maintenance_arguments(workdir, out_errors)


print("🔍 Checking the weekly TRIM and the monthly scrub of every imported ZFS pool...")
zpool_errors = []
check_zpool_maintenance_units(zpool_errors)
check_zpool_maintenance_settings(settings, zpool_errors)
check_zpool_maintenance(zpool_errors)
for line in zpool_errors:
    print(line)
if zpool_errors:
    errors = True

# ---------------------------------------------------------------------------
# /usr/lib/ditana/notify-desktop, which shows a notification to every user
# logged in at a desktop, for programs that run as root, such as the Timeshift
# hooks for /boot below.
#
# The checks run it with stand-ins for loginctl, getent, systemd-run, timeout
# and notify-send on a PATH that holds nothing else but bash, so that no check
# can reach logind, the service manager, a session bus or a desktop of the
# machine that runs them. The stand-ins find the scenario, and write down what
# they are asked, in the directory they lie in: the stand-in for systemd-run
# starts notify-send as systemd starts a service, with an environment that
# holds nothing of the check. They run it as a caller running as root might,
# with things of its own that are not to reach notify-send: a file open beyond
# stderr, a file as stdin and pipes as stdout and stderr, a terminal as the
# controlling terminal of its session, a working directory, and variables in
# the environment.
# ---------------------------------------------------------------------------

NOTIFY_DESKTOP = '/usr/lib/ditana/notify-desktop'

# The longest that a run of notify-desktop may take, in seconds, as its comment
# promises: whatever it asks logind, the user database and a session bus gets
# the time that is left of that, so that a session bus that does not answer
# holds up the caller, a Timeshift hook among them, no longer than that,
# however many users are at a desktop.
NOTIFY_DESKTOP_LIMIT = 10

# What the stand-in for timeout gives a call at most, in place of the duration
# it is asked for, and the stand-in for systemd-run a service, in place of the
# time the service may run and of the time it waits for the service to end
# once it has sent the signal to stop, so that the check of a session bus that
# does not answer waits that long and no longer; how much later than
# NOTIFY_DESKTOP_LIMIT seconds after the start of a run a check lets a call or
# a service end, for the time that starting notify-desktop and a stand-in
# takes; and how long a run may take before a check considers it stalled.
NOTIFY_DESKTOP_SHORT_TIMEOUT = 2
NOTIFY_DESKTOP_SLACK = 1
NOTIFY_DESKTOP_RUN_TIMEOUT = 30

# How long systemd waits for a service to end once it has sent it KillSignal=,
# SIGTERM unless set, to stop it, before it sends SIGKILL, where
# TimeoutStopSec= is not set: DefaultTimeoutStopSec= of systemd.
SYSTEMD_TIMEOUT_STOP_SEC = 90

# The variable in the environment of the caller that is not to reach
# notify-send; the caller's PATH, the directory of the stand-ins, is not to
# reach it either.
NOTIFY_CALLER_VARIABLE = 'DITANA_CHECK_CALLER'

# How the caller comes to hold a terminal as the controlling terminal of its
# session, as root does at a terminal: started in a session of its own, this
# Python program makes the terminal at the file descriptor in its first
# argument the controlling terminal of that session, closes the descriptor,
# and hands over to the rest of its arguments, notify-desktop and what it is
# called with. Where the terminal does not become the controlling one, ioctl
# fails, and the run with it, before notify-desktop starts. It is a program of
# its own rather than a preexec_fn of subprocess, which is not safe while
# other threads run, and the checks before may have left some behind.
NOTIFY_CALLER_AT_TERMINAL = ("import fcntl, os, sys, termios; terminal = int(sys.argv[1]); "
                             "fcntl.ioctl(terminal, termios.TIOCSCTTY, 0); os.close(terminal); "
                             "os.execv(sys.argv[2], sys.argv[2:])")

# What the stand-ins have in common: where they lie, and the scenario there;
# how a stand-in refuses a call it does not expect, with status 2, writing the
# call down in stray.log; how one writes down its call in calls.log, with
# whether it runs under timeout, as the child of a process of that name; and
# what its process holds of whoever started it: the file descriptors, what
# stdin, stdout and stderr are, "the journal" for the file that stands in for
# the journal beside them, and the controlling terminal, as the device number
# that /proc/self/stat gives for it, 0 where there is none. A stand-in asks
# that first, while it holds no file of its own open.
NOTIFY_STAND_IN_PREAMBLE = r'''#!PYTHON -IS
import json, os, re, signal, sys, time

here = os.path.dirname(os.path.abspath(sys.argv[0]))
args = sys.argv[1:]
with open(os.path.join(here, "scenario.json")) as f:
    scenario = json.load(f)


def refuse():
    with open(os.path.join(here, "stray.log"), "a") as f:
        f.write(json.dumps([os.path.basename(sys.argv[0])] + args) + "\n")
    print(f"stand-in: unexpected arguments {args}", file=sys.stderr)
    sys.exit(2)


def log_call():
    try:
        with open(f"/proc/{os.getppid()}/comm") as f:
            parent = f.read().strip()
    except OSError:
        parent = None
    with open(os.path.join(here, "calls.log"), "a") as f:
        f.write(json.dumps({"name": os.path.basename(sys.argv[0]), "args": args,
                            "bounded": parent == "timeout"}) + "\n")


def target(fd):
    try:
        path = os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return None
    return "the journal" if path == os.path.join(here, "journal") else path


def holding():
    fds = sorted(int(fd) for fd in os.listdir("/proc/self/fd") if os.path.exists(f"/proc/self/fd/{fd}"))
    with open("/proc/self/stat") as f:
        terminal = int(f.read().rsplit(")", 1)[1].split()[4])
    return {"fds": fds, "stdin": target(0), "stdout": target(1), "stderr": target(2), "terminal": terminal}


'''

# The stand-in for loginctl. «loginctl list-sessions --no-legend» lists the
# sessions of the scenario in the columns of systemd 262, right-aligned as
# there; «loginctl show-session [--property=NAME | -p NAME]... [--] ID» prints
# NAME=VALUE for each property asked for, in an order of its own, as loginctl
# prints them in the order of the bus and not of its arguments, and fails as
# loginctl does for a session that it does not know. Where the sessions of the
# scenario are None, logind cannot be reached, and every call fails as loginctl
# does without a system bus.
LOGINCTL_STAND_IN = NOTIFY_STAND_IN_PREAMBLE + r'''
log_call()
sessions = scenario["sessions"]
if args == ["list-sessions", "--no-legend"]:
    if sessions is None:
        print("Failed to connect to system scope bus via local transport: No such file or directory",
              file=sys.stderr)
        sys.exit(1)
    for session, properties in sessions.items():
        print(f"{session:>7} {properties['User']:>4} {properties['Name']} {properties.get('Seat', '-')} 4242 "
              f"{properties['Class']} {properties.get('TTY', '-')} no -")
    sys.exit(0)
if args[:1] != ["show-session"]:
    refuse()
wanted, rest = [], args[1:]
while rest and rest[0].startswith("-"):
    option = rest.pop(0)
    if option == "--":
        break
    if option.startswith("--property="):
        wanted.append(option.split("=", 1)[1])
    elif option in ("-p", "--property") and rest:
        wanted.append(rest.pop(0))
    else:
        refuse()
if len(rest) != 1:
    refuse()
if sessions is None:
    print("Failed to connect to system scope bus via local transport: No such file or directory", file=sys.stderr)
    sys.exit(1)
if rest[0] not in sessions:
    print(f"Failed to get session path: No session '{rest[0]}' known", file=sys.stderr)
    sys.exit(1)
for name, value in sorted(sessions[rest[0]].items(), reverse=True):
    if not wanted or name in wanted:
        print(f"{name}={value}")
'''

# The stand-in for getent: «getent passwd UID» prints the line of /etc/passwd
# of a user of the scenario, and ends with 2, as getent does, for a uid that
# no user has.
GETENT_STAND_IN = NOTIFY_STAND_IN_PREAMBLE + r'''
log_call()
if len(args) != 2 or args[0] != "passwd":
    refuse()
if args[1] not in scenario["users"]:
    sys.exit(2)
name, gid = scenario["users"][args[1]]
print(f"{name}:x:{args[1]}:{gid}::/home/{name}:/bin/bash")
'''

# The stand-in for systemd-run, which has the service manager start a program
# as a service of its own. It starts the program as systemd does: from a
# stand-in for the service manager, which runs in a session of its own, out of
# reach of whatever ends systemd-run and its process group; in a session of
# its own as well, with no controlling terminal, / as its working directory,
# stdin from /dev/null, stdout and stderr to the journal, here the file
# journal beside it, and no other file descriptor; with an identity that it
# writes down for that process in identity-PID.json beside it: the uid that
# --uid names, root without it, the primary group of that user, or the group
# that --gid names, and the user's supplementary groups for any user but
# root; and with the environment that systemd gives a service, the user's
# HOME, USER, LOGNAME and SHELL among it, and what --setenv sets, which takes
# a variable named without a value from the environment of systemd-run.
# Unless --expand-environment=no, it expands ${NAME} and $$ in the arguments,
# and an argument that is $NAME alone into the words of that variable, as
# systemd does. It finds the program on its own PATH, as systemd-run does.
# Once the service has run for RuntimeMaxSec=, it sends KillSignal=, SIGTERM
# unless set, to the service, and SIGKILL once TimeoutStopSec= has passed
# since, SYSTEMD_TIMEOUT_STOP_SEC unless set, where 0 stands for no limit, as
# in systemd; it shortens each to NOTIFY_DESKTOP_SHORT_TIMEOUT seconds, as the
# stand-in for timeout does. A service that failed stays among the failed
# units, in failed-units.log beside it, unless --collect. With --wait, it
# ends once the service has ended, as systemd-run does: with 0 where it
# succeeded, the exit status of the program where it failed with one, 255
# where a signal ended it, and 1 where its time was up; a user that the user
# database does not know fails the service with 217, as in systemd. Without
# --wait, it ends with 0 at once. It writes down each call in systemd-run.log
# beside it, with what it got: the options, how long the service may run, the
# signal that ends it then, how long it waits for it after that, in seconds,
# None for no limit, the variables, the program and its arguments, and when it
# was asked; and it refuses any other option or property, and a call without
# a program.
SYSTEMD_RUN_STAND_IN = NOTIFY_STAND_IN_PREAMBLE + r'''
log_call()
asked = time.monotonic()


def seconds(span):
    if span == "infinity":
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(us|ms|s|min)?", span)
    if match is None:
        refuse()
    return float(match.group(1)) * {"us": 1e-6, "ms": 1e-3, "s": 1, "min": 60, None: 1}[match.group(2)]


def signal_number(name):
    try:
        return int(name) if name.isdigit() else int(signal.Signals[name if name.startswith("SIG") else "SIG" + name])
    except KeyError:
        refuse()


options = {"wait": False, "collect": False, "expand": True, "uid": None, "gid": None}
properties = {"RuntimeMaxSec": "infinity", "KillSignal": "SIGTERM", "TimeoutStopSec": "TIMEOUT_STOP_SEC"}
variables, rest = {}, list(args)
while rest and rest[0].startswith("-"):
    option = rest.pop(0)
    if option == "--":
        break
    name, eq, value = option.partition("=")
    if name in ("--uid", "--gid", "--property", "-p", "--setenv", "-E", "--expand-environment") and not eq:
        value = rest.pop(0) if rest else refuse()
    if option == "--wait":
        options["wait"] = True
    elif option in ("--collect", "-G"):
        options["collect"] = True
    elif option in ("--quiet", "-q"):
        pass
    elif name in ("--uid", "--gid"):
        options[name[2:]] = value
    elif name == "--expand-environment" and value in ("yes", "no"):
        options["expand"] = value == "yes"
    elif name in ("--property", "-p") and "=" in value and value.partition("=")[0] in properties:
        key, _, setting = value.partition("=")
        properties[key] = setting
    elif name in ("--setenv", "-E"):
        key, eq, setting = value.partition("=")
        if eq:
            variables[key] = setting
        elif key in os.environ:
            variables[key] = os.environ[key]
    else:
        refuse()
if not rest:
    refuse()
runtime_max, kill_signal = seconds(properties["RuntimeMaxSec"]), signal_number(properties["KillSignal"])
stop_timeout = seconds(properties["TimeoutStopSec"]) or None
with open(os.path.join(here, "systemd-run.log"), "a") as f:
    f.write(json.dumps({**options, "runtime_max": runtime_max, "kill_signal": kill_signal,
                        "stop_timeout": stop_timeout, "variables": variables, "argv": rest, "at": asked}) + "\n")

program = rest[0]
if "/" not in program:
    program = next((os.path.join(d, program) for d in os.environ.get("PATH", "").split(":")
                    if d and os.access(os.path.join(d, program), os.X_OK)), None)
    if program is None:
        print(f"Failed to find executable {rest[0]}: No such file or directory", file=sys.stderr)
        sys.exit(1)
uid = options["uid"] or "0"
if not uid.isdigit():
    uid = next((key for key, (user_name, _) in scenario["users"].items() if user_name == uid), "unknown")
user = ["root", "0"] if uid == "0" else scenario["users"].get(uid)
if user is not None:
    identity = {"uid": uid, "gid": options["gid"] or user[1], "init-groups": uid != "0"}
    environment = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/bin", "INVOCATION_ID": "5ca1ab1e" * 4}
    if options["uid"] is not None:
        environment.update(HOME=f"/home/{user[0]}", USER=user[0], LOGNAME=user[0], SHELL="/bin/bash")
    environment.update(variables)


def replaced(match):
    return "$" if match.group(1) is None else environment.get(match.group(1), "")


def expanded(words):
    result = []
    for word in words:
        alone = re.fullmatch(r"\$([A-Za-z_][A-Za-z0-9_]*)", word)
        if alone:
            result += environment.get(alone.group(1), "").split()
        else:
            result.append(re.sub(r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)\}", replaced, word))
    return result


def stop(pid, sig):
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def wait(pid, limit):
    end = None if limit is None else time.monotonic() + min(limit, SHORT_TIMEOUT)
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return status
        if end is not None and time.monotonic() >= end:
            return None
        time.sleep(0.01)


def failed(outcome):
    if not options["collect"]:
        with open(os.path.join(here, "failed-units.log"), "a") as f:
            f.write(json.dumps({"uid": uid, "outcome": outcome}) + "\n")
    return outcome


def manage():
    if user is None:
        return failed("exit 217")
    argv = [program] + (expanded(rest[1:]) if options["expand"] else rest[1:])
    service = os.fork()
    if service == 0:
        try:
            with open(os.path.join(here, f"identity-{os.getpid()}.json"), "w") as f:
                json.dump(identity, f)
            os.setsid()
            os.chdir("/")
            os.dup2(os.open("/dev/null", os.O_RDONLY), 0)
            journal = os.open(os.path.join(here, "journal"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            os.dup2(journal, 1)
            os.dup2(journal, 2)
            for fd in os.listdir("/proc/self/fd"):
                if int(fd) > 2:
                    try:
                        os.close(int(fd))
                    except OSError:
                        pass
            os.execve(argv[0], argv, {**environment, "SYSTEMD_EXEC_PID": str(os.getpid())})
        finally:
            os._exit(203)
    status = wait(service, runtime_max)
    if status is None:
        stop(service, kill_signal)
        if kill_signal != signal.SIGKILL:
            stop(service, signal.SIGCONT)
            if wait(service, stop_timeout) is not None:
                return failed("timeout")
        stop(service, signal.SIGKILL)
        os.waitpid(service, 0)
        return failed("timeout")
    if os.WIFSIGNALED(status):
        return failed(f"signal {os.WTERMSIG(status)}")
    if os.WEXITSTATUS(status):
        return failed(f"exit {os.WEXITSTATUS(status)}")
    return "exit 0"


reader, writer = os.pipe()
if os.fork() == 0:
    os.close(reader)
    os.setsid()
    outcome = manage()
    try:
        os.write(writer, outcome.encode())
    except OSError:
        pass
    os._exit(0)
os.close(writer)
if not options["wait"]:
    sys.exit(0)
outcome = os.read(reader, 64).decode().split()
if outcome[:1] == ["exit"]:
    sys.exit(int(outcome[1]))
sys.exit(255 if outcome[:1] == ["signal"] else 1)
'''

# The stand-in for timeout: it writes down the duration it is asked for, in
# seconds, when it is asked, and for which program, in timeout.log beside it,
# and runs the real timeout with that duration, or NOTIFY_DESKTOP_SHORT_TIMEOUT
# seconds where it is longer. It refuses an option before the duration, and a
# duration of 0, which timeout takes for no limit at all.
TIMEOUT_STAND_IN = NOTIFY_STAND_IN_PREAMBLE + r'''
seconds = re.fullmatch(r"(\d+(?:\.\d+)?)s?", args[0]) if len(args) > 1 else None
if seconds is None or float(seconds.group(1)) <= 0:
    refuse()
duration = float(seconds.group(1))
with open(os.path.join(here, "timeout.log"), "a") as f:
    f.write(json.dumps({"duration": duration, "at": time.monotonic(), "program": args[1]}) + "\n")
os.execv("REAL_TIMEOUT", ["timeout", str(min(duration, SHORT_TIMEOUT))] + args[1:])
'''

# The stand-in for notify-send: it writes down its arguments, the identity
# that the stand-in for systemd-run gave its process, None where something
# else started it, the session bus it would talk to, and what it got from
# whoever started it: the file descriptors it holds, what stdin, stdout and
# stderr are, its controlling terminal, its working directory and its
# environment; one JSON object per call in notify-send.log beside it. For a
# uid that the scenario lists in "failing" it fails as notify-send does where
# no notification daemon can be started; for one in "hanging" it waits a
# minute first, as where the session bus does not answer; and for one in
# "traced" it waits a minute taking no notice of SIGTERM, as where another
# process of the user holds it stopped under ptrace, which keeps every signal
# from it but SIGKILL until the tracer lets go.
NOTIFY_SEND_STAND_IN = NOTIFY_STAND_IN_PREAMBLE + r'''
held = holding()
try:
    with open(os.path.join(here, f"identity-{os.getpid()}.json")) as f:
        identity = json.load(f)
except FileNotFoundError:
    identity = None
with open(os.path.join(here, "notify-send.log"), "a") as f:
    f.write(json.dumps({"argv": args, "identity": identity, "bus": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
                        **held, "cwd": os.getcwd(), "environment": dict(os.environ)}) + "\n")
uid = identity.get("uid") if identity else None
if uid in scenario["traced"]:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
if uid in scenario["hanging"]:
    time.sleep(60)
if uid in scenario["failing"]:
    print("Failed to show notification: GDBus.Error:org.freedesktop.DBus.Error.NameHasNoOwner: "
          "Could not activate remote peer 'org.freedesktop.Notifications': unit failed", file=sys.stderr)
    sys.exit(1)
'''

# The users of the scenarios, by uid: their names and their primary groups. The
# primary group of alice is users, not a group of her own, so that a check can
# tell the one from the uid. 967 stands for the account that greetd runs its
# greeter as, whose uid the installation assigns.
NOTIFY_USERS = {
    "1000": ["operator", "1000"],
    "1001": ["alice", "100"],
    "1002": ["bob", "1002"],
    "1003": ["carol", "1003"],
    "1004": ["dave", "1004"],
    "967": ["greeter", "967"],
}

# The sessions of the scenarios, as logind holds them. operator works at a
# Wayland desktop and has the session of his service manager besides, which
# systemd 256 and later list; alice is logged in at an X11 desktop on another
# virtual terminal, so that her session is online but not active; dave holds
# two Wayland sessions.
DESKTOP_SESSIONS = {
    "1": {"User": 1000, "Name": "operator", "Class": "manager", "Type": "unspecified", "State": "active"},
    "3": {"User": 1000, "Name": "operator", "Class": "user", "Type": "wayland", "State": "active",
          "Seat": "seat0", "TTY": "tty1"},
    "4": {"User": 1001, "Name": "alice", "Class": "user", "Type": "x11", "State": "online", "Seat": "seat0",
          "TTY": "tty2"},
    "7": {"User": 1004, "Name": "dave", "Class": "user", "Type": "wayland", "State": "online", "Seat": "seat0",
          "TTY": "tty3"},
    "c8": {"User": 1004, "Name": "dave", "Class": "user", "Type": "wayland", "State": "active"},
}

# Sessions that are none at a desktop: greetd's greeter, a graphical one
# here; a login over ssh; and the session of a user who has logged out while
# some of her processes still run.
OTHER_SESSIONS = {
    "2": {"User": 967, "Name": "greeter", "Class": "greeter", "Type": "wayland", "State": "active",
          "Seat": "seat0", "TTY": "tty1"},
    "5": {"User": 1002, "Name": "bob", "Class": "user", "Type": "tty", "State": "active", "TTY": "pts/0"},
    "6": {"User": 1003, "Name": "carol", "Class": "user", "Type": "wayland", "State": "closing"},
}

# A title and a text as a caller passes them: the text begins with dashes, and
# notify-send must not take it for an option.
NOTIFY_TITLE = 'Timeshift: /boot'
NOTIFY_TEXT = '--help is not an option here: a text that begins with dashes.'


def notify_desktop_run(workdir, sessions, args=(NOTIFY_TITLE, NOTIFY_TEXT), failing=(), hanging=(), traced=()):
    """Runs notify-desktop with ARGS, where logind holds SESSIONS, and where notify-send fails for the uids in FAILING, hangs for those in HANGING, and hangs taking no notice of SIGTERM for those in TRACED, as a caller running as root might.

    The caller holds a file open as a descriptor beyond stderr, gives
    notify-desktop a file as stdin and pipes as stdout and stderr, runs it in
    a session of its own with a terminal as its controlling terminal and in a
    directory of its own, and has NOTIFY_CALLER_VARIABLE and its PATH in its
    environment.

    Returns the exit status, stdout and stderr; "caller", the variables of
    the caller's environment; "sent", the calls of notify-send as the
    stand-in writes them down; "calls", the calls of loginctl, getent and
    systemd-run, with whether each ran under timeout; "timeouts", the calls
    of timeout, with the duration each was asked for and the time it was
    asked, in seconds after the start of the run; "services", the calls of
    systemd-run as its stand-in writes them down, with the time each was
    asked, likewise; "failed_units", the services that failed and stayed
    among the failed units; and "stray", the calls that a stand-in refused.
    Returns None where it did not end within NOTIFY_DESKTOP_RUN_TIMEOUT
    seconds.
    """
    stubs = tempfile.mkdtemp(dir=workdir)
    timeout_source = TIMEOUT_STAND_IN.replace("REAL_TIMEOUT", shutil.which("timeout"), 1)
    timeout_source = timeout_source.replace("SHORT_TIMEOUT", str(NOTIFY_DESKTOP_SHORT_TIMEOUT), 1)
    systemd_run_source = SYSTEMD_RUN_STAND_IN.replace("TIMEOUT_STOP_SEC", str(SYSTEMD_TIMEOUT_STOP_SEC), 1)
    systemd_run_source = systemd_run_source.replace("SHORT_TIMEOUT", str(NOTIFY_DESKTOP_SHORT_TIMEOUT), 1)
    for name, source in (("loginctl", LOGINCTL_STAND_IN), ("getent", GETENT_STAND_IN),
                         ("systemd-run", systemd_run_source), ("timeout", timeout_source),
                         ("notify-send", NOTIFY_SEND_STAND_IN)):
        write_file(os.path.join(stubs, name), source.replace("PYTHON", sys.executable, 1))
        os.chmod(os.path.join(stubs, name), 0o755)
    os.symlink(shutil.which("bash"), os.path.join(stubs, "bash"))
    write_file(os.path.join(stubs, "scenario.json"), json.dumps({
        "sessions": sessions, "users": NOTIFY_USERS, "failing": [str(uid) for uid in failing],
        "hanging": [str(uid) for uid in hanging], "traced": [str(uid) for uid in traced],
    }))
    caller = {"PATH": stubs, NOTIFY_CALLER_VARIABLE: "root"}
    # The two ends of the caller's terminal: the one that a terminal emulator
    # would hold, and the one that the caller gets.
    emulator, terminal = os.openpty()
    with open(os.path.join(stubs, "held-by-the-caller"), "w") as held, \
            open(os.path.join(stubs, "scenario.json")) as stdin:
        started = time.monotonic()
        try:
            res = subprocess.run([sys.executable, "-IS", "-c", NOTIFY_CALLER_AT_TERMINAL, str(terminal),
                                  os.path.abspath(repo_path(NOTIFY_DESKTOP)), *args],
                                 env=caller, cwd=stubs, stdin=stdin,
                                 pass_fds=(held.fileno(), terminal), start_new_session=True, capture_output=True,
                                 text=True, timeout=NOTIFY_DESKTOP_RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            return None
        finally:
            os.close(terminal)
            os.close(emulator)
    timeouts = [json.loads(line) for line in read_lines(os.path.join(stubs, "timeout.log"))]
    services = [json.loads(line) for line in read_lines(os.path.join(stubs, "systemd-run.log"))]
    return {"status": res.returncode, "stdout": res.stdout, "stderr": res.stderr, "caller": caller,
            "sent": [json.loads(line) for line in read_lines(os.path.join(stubs, "notify-send.log"))],
            "calls": [json.loads(line) for line in read_lines(os.path.join(stubs, "calls.log"))],
            "timeouts": [{**call, "at": call["at"] - started} for call in timeouts],
            "services": [{**call, "at": call["at"] - started} for call in services],
            "failed_units": [json.loads(line) for line in read_lines(os.path.join(stubs, "failed-units.log"))],
            "stray": [json.loads(line) for line in read_lines(os.path.join(stubs, "stray.log"))]}


def expect_notify_desktop_run(label, run, out_errors, status=0):
    """Whether RUN, a run of notify-desktop that LABEL describes, ended with STATUS, wrote nothing to stdout, wrote to stderr exactly where STATUS is not 0, and called no stand-in in a way it refuses, reporting each of those that it did not."""
    if run is None:
        out_errors.append(f"❌ notify-desktop, {label}: did not end within {NOTIFY_DESKTOP_RUN_TIMEOUT} s.")
        return False
    faults = []
    if run["status"] != status:
        faults.append(f"ended with status {run['status']}, expected {status}")
    if run["stdout"]:
        faults.append(f"wrote {run['stdout']!r} to stdout")
    if status == 0 and run["stderr"]:
        faults.append(f"wrote {run['stderr']!r} to stderr, although nothing failed")
    if status != 0 and not run["stderr"]:
        faults.append("said nothing on stderr about what failed")
    if run["stray"]:
        faults.append(f"called {run['stray']!r}, which it is not to call")
    for fault in faults:
        out_errors.append(f"❌ notify-desktop, {label}: {fault}.")
    return not faults


def notify_time_faults(run):
    """What is wrong with the time that RUN gave what it asked: every call of loginctl, getent and systemd-run ran under timeout, timeout ended each NOTIFY_DESKTOP_LIMIT seconds after the start of the run at the latest, give or take NOTIFY_DESKTOP_SLACK, and systemd would have ended the service of notify-send by then as well, also one that takes no notice of SIGTERM."""
    faults = [f"ran {call['name']} {call['args']!r} without timeout" for call in run["calls"] if not call["bounded"]]
    for call in run["timeouts"]:
        if call["at"] + call["duration"] > NOTIFY_DESKTOP_LIMIT + NOTIFY_DESKTOP_SLACK:
            faults.append(f"gave {call['program']} {call['duration']} s through timeout {call['at']:.1f} s after its "
                          f"start, which ends after the {NOTIFY_DESKTOP_LIMIT} s it has altogether")
    for service in run["services"]:
        end = service["at"] + (float("inf") if service["runtime_max"] is None else service["runtime_max"])
        if service["kill_signal"] != signal.SIGKILL:
            end += float("inf") if service["stop_timeout"] is None else service["stop_timeout"]
        if end > NOTIFY_DESKTOP_LIMIT + NOTIFY_DESKTOP_SLACK:
            faults.append(f"had systemd run {service['argv'][0]} as the uid {service['uid']} until {end:.1f} s after "
                          f"its start, where that takes no notice of SIGTERM, which ends after the "
                          f"{NOTIFY_DESKTOP_LIMIT} s it has altogether")
    return faults


def check_notify_desktop_reaches_desktop_users(workdir, out_errors):
    """Every user logged in at a desktop gets the notification once, as a critical one that does not expire, on the user's own session bus, from notify-send, which systemd starts as a service of its own with the user's uid and groups, and nobody else gets it.

    The hooks that use it run as root, and a session bus serves its own user
    alone: notify-send has to run as that user and talk to the bus at
    /run/user/UID/bus. alice's primary group is users, which shows that the
    group comes from her entry in /etc/passwd. Each user gets one
    notification, however many desktop sessions the user holds, since they
    share one bus; a session that is not at a desktop gets none: the greeter,
    even where it is a graphical one, the service manager of a user, a login
    over ssh, and a session whose user has logged out. It is critical and
    asks not to expire, so that it is still on screen when the user looks:
    COSMIC hides one that does not ask so after a few seconds, critical or
    not. The title and the text come after --, so that a text beginning with
    dashes is not taken for an option. Everything that notify-desktop asks
    runs under timeout, and the service of notify-send ends by the time that
    is up.
    """
    run = notify_desktop_run(workdir, {**DESKTOP_SESSIONS, **OTHER_SESSIONS})
    if not expect_notify_desktop_run("users at desktops", run, out_errors):
        return
    expected = {uid: {"uid": uid, "gid": NOTIFY_USERS[uid][1], "init-groups": True}
                for uid in ("1000", "1001", "1004")}
    got = {}
    for call in run["sent"]:
        uid = (call["identity"] or {}).get("uid")
        if uid in got:
            out_errors.append(f"❌ notify-desktop, users at desktops: notified the uid {uid} more than once.")
        got[uid] = call
        if call["identity"] is None or call["identity"] != expected.get(uid):
            out_errors.append(f"❌ notify-desktop, users at desktops: ran notify-send with the identity "
                              f"{call['identity']!r}; expected one of {sorted(expected.values(), key=str)!r}.")
        if uid and call["bus"] != f"unix:path=/run/user/{uid}/bus":
            out_errors.append(f"❌ notify-desktop, users at desktops: notify-send for the uid {uid} talked to "
                              f"{call['bus']!r}, not to the session bus of that user.")
        if call["argv"][-3:] != ["--", NOTIFY_TITLE, NOTIFY_TEXT]:
            out_errors.append(f"❌ notify-desktop, users at desktops: ran notify-send with {call['argv']!r}; expected "
                              f"it to end with --, the title and the text.")
        if "--urgency=critical" not in call["argv"]:
            out_errors.append(f"❌ notify-desktop, users at desktops: ran notify-send with {call['argv']!r}, which "
                              f"does not make the notification critical.")
        if "--expire-time=0" not in call["argv"]:
            out_errors.append(f"❌ notify-desktop, users at desktops: ran notify-send with {call['argv']!r}, which "
                              f"does not ask the notification not to expire, so that COSMIC hides it after a few "
                              f"seconds.")
    if sorted(got, key=str) != sorted(expected):
        out_errors.append(f"❌ notify-desktop, users at desktops: notified the uids {sorted(got, key=str)!r}; "
                          f"expected {sorted(expected)!r}, the users at a desktop.")
    for fault in notify_time_faults(run):
        out_errors.append(f"❌ notify-desktop, users at desktops: {fault}.")


def check_notify_desktop_escapes_markup(workdir, out_errors):
    """notify-desktop passes on an &, a < and a > in the text as &amp;, &lt; and &gt;, and the title as it is.

    mako and xfce4-notifyd read the text of a notification as Pango markup,
    in which & begins an entity and < a tag, so that a text holding either
    would not show as it stands. cosmic-notifications 1.12 reads the tags
    but not the entities, although it announces body-markup, and shows
    &amp; as it is written. The title is plain text to every notification
    daemon, and mako escapes it itself: escaped, it would show &amp;. From
    bash 5.2 on, an unquoted & in the replacement of ${TEXT//</&lt;} stands
    for what the pattern matched, which turns < into <lt;.
    """
    title, text = "Timeshift & /boot <1>", "-- a & b <i>c</i> -> d"
    run = notify_desktop_run(workdir, DESKTOP_SESSIONS, args=(title, text))
    if not expect_notify_desktop_run("markup", run, out_errors):
        return
    expected = ["--", title, "-- a &amp; b &lt;i&gt;c&lt;/i&gt; -&gt; d"]
    if not run["sent"]:
        out_errors.append("❌ notify-desktop, markup: notified nobody.")
    for call in run["sent"]:
        if call["argv"][-3:] != expected:
            out_errors.append(f"❌ notify-desktop, markup: ran notify-send with {call['argv'][-3:]!r} at its end; "
                              f"expected {expected!r}.")


def check_notify_desktop_keeps_dollar_signs(workdir, out_errors):
    """notify-desktop passes on a title and a text with $ in them as they stand.

    systemd expands ${NAME} and $$ in the arguments of a service, and an
    argument that is $NAME alone into the words of that variable, unless
    systemd-run asks it not to (--expand-environment=no). In a virtual machine
    with systemd 262, the arguments "a ${HOME} b", "$$" and "$HOME" of a
    service started as root reached the program as "a  b", "$" and nothing
    at all. A title or a text is no command line, and shows as it is written.
    """
    title, text = "$USER", "${HOME} and $$ stay as they are, and so does $HOME"
    run = notify_desktop_run(workdir, DESKTOP_SESSIONS, args=(title, text))
    if not expect_notify_desktop_run("dollar signs", run, out_errors):
        return
    if not run["sent"]:
        out_errors.append("❌ notify-desktop, dollar signs: notified nobody.")
    for call in run["sent"]:
        if call["argv"][-3:] != ["--", title, text]:
            out_errors.append(f"❌ notify-desktop, dollar signs: ran notify-send with {call['argv'][-3:]!r} at its "
                              f"end; expected {['--', title, text]!r}.")


def check_notify_desktop_leaves_the_caller_behind(workdir, out_errors):
    """notify-send gets nothing of its caller, as systemd starts it as a service of its own: stdin from /dev/null, stdout and stderr to the journal, no other file descriptor, no controlling terminal, / as its working directory, and no variable of the caller's environment, its PATH among them.

    The caller runs as root, and notify-send as the user, whose other
    processes may be allowed to trace it, as with Ditana's option for
    kernel.yama.ptrace_scope=0, and to use whatever it holds: a file of root's
    left open, a terminal or a pipe of root's, or a directory that the user
    could not enter otherwise. Through root's terminal, as stderr or as the
    controlling terminal, which /dev/tty opens for any process that has one,
    another process of the user would read what root types there:
    pidfd_getfd hands it a copy of stderr. notify-desktop used to run
    notify-send itself, through setpriv, and to take these away one by one:
    stderr and the controlling terminal stayed with it at first, and root's
    session keyring, which the user's processes could read and add keys to
    through it, to the end, as whatever nobody takes away stays with a
    process that root's process starts. A service that systemd starts holds
    none of them, and gets a session keyring of its own. The caller here
    holds a terminal as the controlling terminal of its session, as root does
    at one, and the stand-in for systemd-run starts notify-send as systemd
    does, from what notify-desktop asks of it.
    """
    run = notify_desktop_run(workdir, DESKTOP_SESSIONS)
    if not expect_notify_desktop_run("the caller's things", run, out_errors):
        return
    if not run["sent"]:
        out_errors.append("❌ notify-desktop, the caller's things: notified nobody.")
    for call in run["sent"]:
        faults = []
        if call["fds"] != [0, 1, 2]:
            faults.append(f"held the file descriptors {call['fds']!r}; expected 0, 1 and 2 alone")
        for stream, expected in (("stdin", "/dev/null"), ("stdout", "the journal"), ("stderr", "the journal")):
            if call[stream] != expected:
                faults.append(f"had {call[stream]!r} as {stream}; expected {expected}")
        if call["terminal"]:
            faults.append("held a controlling terminal")
        if call["cwd"] != "/":
            faults.append(f"ran in {call['cwd']!r}; expected /")
        for name, value in run["caller"].items():
            if call["environment"].get(name) == value:
                faults.append(f"got {name}={value} from the environment of the caller")
        for fault in faults:
            out_errors.append(f"❌ notify-desktop, the caller's things: notify-send {fault}.")


def check_notify_desktop_leaves_no_failed_unit(workdir, out_errors):
    """Where notify-send fails, its service leaves no failed unit behind.

    systemd keeps a service that failed loaded, in the state failed, until
    someone resets it, unless it is to unload it then as well (--collect):
    systemctl --failed lists it, and the system counts as degraded. In a
    virtual machine with systemd 262, one systemd-run --wait false was enough
    for systemctl is-system-running to say degraded. A notification that did
    not reach a user is no failure of the system, and notify-desktop reports
    it itself.
    """
    run = notify_desktop_run(workdir, DESKTOP_SESSIONS, failing=(1000,))
    if not expect_notify_desktop_run("failed units", run, out_errors, status=1):
        return
    if not run["services"]:
        out_errors.append("❌ notify-desktop, failed units: had systemd start no service.")
    if run["failed_units"]:
        out_errors.append(f"❌ notify-desktop, failed units: left {run['failed_units']!r} among the failed units.")


def check_notify_desktop_nobody_at_desktop(workdir, out_errors):
    """Where nobody is logged in at a desktop, notify-desktop runs no notify-send, says nothing and ends with 0, also where logind cannot be reached.

    This is the rescue system of the installation medium, where a restore
    runs the hooks of the installed system, a server without a desktop, and
    a Timeshift schedule that fires with nobody logged in. A notification
    that has nobody to go to is not a failure: it falls away, and the caller
    goes on as before.
    """
    for label, sessions in (("no session at all", {}), ("sessions at no desktop", OTHER_SESSIONS),
                            ("logind out of reach", None)):
        run = notify_desktop_run(workdir, sessions)
        if expect_notify_desktop_run(label, run, out_errors) and run["sent"]:
            out_errors.append(f"❌ notify-desktop, {label}: ran notify-send {run['sent']!r}; expected it to "
                              f"notify nobody.")


def check_notify_desktop_failures(workdir, out_errors):
    """Where the notification does not reach a user, notify-desktop still notifies the others, names each user it did not reach on stderr, and ends with 1; where a session bus does not answer, or another process of the user holds notify-send stopped under ptrace, the others get what is left of NOTIFY_DESKTOP_LIMIT seconds altogether.

    notify-send fails where no notification daemon answers, and a user may
    have no entry in /etc/passwd by the time it runs. Where the session bus
    of a user does not answer, systemd kills notify-send once the time is up,
    and timeout ends systemd-run, here after NOTIFY_DESKTOP_SHORT_TIMEOUT
    seconds: a Timeshift hook that shows a notification would otherwise wait
    as long as the bus does, and Timeshift with it. The user's other
    processes may also hold notify-send stopped under ptrace, which keeps
    every signal from it but SIGKILL until they let go, as carol's
    notify-send takes no notice of SIGTERM here: in a virtual machine, a
    notify-send held for 25 seconds held up notify-desktop for 25 seconds
    while it still ran notify-send itself, through timeout, which sends
    SIGTERM and then waits. The limit holds for the whole run, not for each
    user: alice and carol, whom it does not reach in time, would hold up the
    caller twice as long otherwise, and whichever comes first, a call follows
    it that has to make do with what is left.
    """
    sessions = dict(DESKTOP_SESSIONS)
    sessions["9"] = {"User": 1005, "Name": "erin", "Class": "user", "Type": "wayland", "State": "active"}
    sessions["10"] = {"User": 1003, "Name": "carol", "Class": "user", "Type": "wayland", "State": "active"}
    run = notify_desktop_run(workdir, sessions, failing=(1000,), hanging=(1001,), traced=(1003,))
    if not expect_notify_desktop_run("users it does not reach", run, out_errors, status=1):
        return
    reached = [call for call in run["sent"] if (call["identity"] or {}).get("uid") == "1004"]
    if len(reached) != 1:
        out_errors.append(f"❌ notify-desktop, users it does not reach: notified dave {len(reached)} times, the "
                          f"one user whose bus answers; expected once.")
    for name in ("operator", "alice", "carol", "the user with the uid 1005"):
        if name not in run["stderr"]:
            out_errors.append(f"❌ notify-desktop, users it does not reach: did not name {name} on stderr; it wrote "
                              f"{run['stderr']!r}.")
    for fault in notify_time_faults(run):
        out_errors.append(f"❌ notify-desktop, users it does not reach: {fault}.")


def check_notify_desktop_usage(workdir, out_errors):
    """Called with anything but a title and a text, notify-desktop asks nobody, shows nothing, and ends with 2 and its usage on stderr."""
    for args in ((), (NOTIFY_TITLE,), (NOTIFY_TITLE, NOTIFY_TEXT, "a third")):
        run = notify_desktop_run(workdir, DESKTOP_SESSIONS, args=args)
        label = f"{len(args)} arguments"
        if expect_notify_desktop_run(label, run, out_errors, status=2) and (run["sent"]
                                                                            or "usage:" not in run["stderr"]):
            out_errors.append(f"❌ notify-desktop, {label}: ran notify-send {run['sent']!r} and wrote "
                              f"{run['stderr']!r}; expected its usage and nothing else.")


def check_notify_desktop(out_errors):
    with tempfile.TemporaryDirectory() as workdir:
        check_notify_desktop_reaches_desktop_users(workdir, out_errors)
        check_notify_desktop_escapes_markup(workdir, out_errors)
        check_notify_desktop_keeps_dollar_signs(workdir, out_errors)
        check_notify_desktop_leaves_the_caller_behind(workdir, out_errors)
        check_notify_desktop_leaves_no_failed_unit(workdir, out_errors)
        check_notify_desktop_nobody_at_desktop(workdir, out_errors)
        check_notify_desktop_failures(workdir, out_errors)
        check_notify_desktop_usage(workdir, out_errors)


print("🔍 Checking notify-desktop, which shows a notification to the users logged in at a desktop...")
notify_errors = []
check_notify_desktop(notify_errors)
for line in notify_errors:
    print(line)
if notify_errors:
    errors = True

# ---------------------------------------------------------------------------
# The Timeshift hooks that copy /boot into every btrfs snapshot and write it
# back when the snapshot is restored.
#
# The checks run the hooks as Timeshift does, with TS_SNAPSHOT_PATH naming a
# snapshot, against a system in a temporary directory: its root, which
# DITANA_ROOT names, with /boot and the EFI system partition below it at
# /boot/efi, and the top level of its btrfs file system as Timeshift mounts it
# below /run/timeshift, with the snapshots in timeshift-btrfs/snapshots. PATH
# holds stand-ins for btrfs, mountpoint, rsync and systemd-cat, the programs
# of BOOT_HOOK_TOOLS, and nothing else, so that no check can reach the /boot or
# the journal of the machine that runs them. The stand-in for rsync runs the
# real one. In place of notify-desktop the root holds a stand-in that writes
# down what it is asked to show, so that no check reaches a desktop either.
# ---------------------------------------------------------------------------

TIMESHIFT_BOOT_SETTING = 'configure-automatic-snapshots-btrfs-boot'
TIMESHIFT_BACKUP_HOOK = '/etc/timeshift/backup-hooks.d/ditana-boot'
TIMESHIFT_RESTORE_HOOK = '/etc/timeshift/restore-hooks.d/ditana-boot'

# The title of the notifications of the hooks, the identifier of their lines
# in the journal, and the command that shows those lines, to which a
# notification points for the whole line.
BOOT_HOOK_TITLE = 'Timeshift: /boot'
BOOT_HOOK_IDENTIFIER = 'ditana-boot'
BOOT_HOOK_JOURNAL = f'journalctl -t {BOOT_HOOK_IDENTIFIER}'

# What the notifications of the hooks begin with, what to do: after a snapshot
# that holds no copy of /boot, after a restore whose copy into "Before
# restoring ..." failed, and after a restore that may leave a system that does
# not start.
BOOT_ACTION_SNAPSHOT = 'Make room on the disk and take a new snapshot'
BOOT_ACTION_RESTORE_AGAIN = 'Make room on the disk and redo the restore before restarting'
BOOT_ACTION_RESCUE = 'If the system does not start, use the Ditana rescue system'

# How much of a notification mako, the notification daemon of niri and Wayfire,
# shows by default: a box of 300 by 100 pixels, of which a padding of 5 and a
# border of 2 leave 286 by 86 for the title in bold on the first line and the
# text below it, in 10-point monospace, which the setting
# monospace-font-family makes JetBrainsMono Nerd Font Mono. Its characters are
# 8 pixels wide and its lines 18 pixels high: 35 characters to a line, and four
# lines, after which mako cuts the rest off with an ellipsis. DejaVu Sans Mono,
# whose lines are 17 pixels high, would leave room for a fifth.
MAKO_COLUMNS = 35
MAKO_LINES = 4

# The directories whose executables Timeshift runs through run-parts, after
# each snapshot and after each restore.
TIMESHIFT_HOOK_DIRS = ('/etc/timeshift/backup-hooks.d/', '/etc/timeshift/restore-hooks.d/')

# The names that run-parts runs when called as Timeshift calls it, without
# --lsbsysinit or --regex: the run-parts of debianutils, which Arch ships as
# the package run-parts, silently passes over any other file.
RUN_PARTS_NAME_RE = re.compile(r'[A-Za-z0-9_-]+')

# The programs that the hooks call besides btrfs, mountpoint and rsync, bash
# for their #! line among them.
BOOT_HOOK_TOOLS = ('bash', 'sed', 'rm', 'mv')

# How long a run of a hook may take before a check considers it stalled.
BOOT_HOOK_TIMEOUT = 30

# Snapshot names as Timeshift gives them: an older snapshot, the one that is
# restored, and the one that Timeshift takes before the restore, "Before
# restoring ...".
OLDER_SNAPSHOT = '2026-12-01_08-00-00'
RESTORED_SNAPSHOT = '2026-12-10_09-00-00'
BEFORE_RESTORING = '2026-12-11_17-30-00'

# The UUIDs of the subvolumes: the one mounted at /, which Timeshift moves into
# "Before restoring ...", the @ of the older and of the restored snapshot, both
# snapshots of an earlier state of the system, the @ that Timeshift puts in
# place of the system, a snapshot of the restored one, and the @ of another
# system, which Timeshift moves into "Before restoring ..." where it restores
# that system.
SYSTEM_UUID = '0b5f3c2e-5d41-4c6e-9a43-6f1d2e8c7a10'
OLDER_UUID = '1c6a4d3f-6e52-4d7f-8b54-7a2e3f9d8b21'
RESTORED_UUID = '2d7b5e4a-7f63-4e8a-9c65-8b3f4a0e9c32'
NEXT_UUID = '3e8c6f5b-8a74-4f9b-8d76-9c4a5b1fad43'
OTHER_UUID = '4f9d7a6c-9b85-4a0c-8e87-ad5b6c2fbe54'

# /boot when the snapshot is taken: a kernel with its initramfs, microcode, and
# GRUB with its configuration, a module and its environment block. The symlink
# vmlinuz and the lost+found of ext4 are added by boot_system().
BOOT_AT_SNAPSHOT = {
    'vmlinuz-linux-lts': 'kernel 6.12.60\n',
    'initramfs-linux-lts.img': 'initramfs of 6.12.60\n',
    'intel-ucode.img': 'microcode 20261110\n',
    'grub/grub.cfg': "menuentry 'Ditana GNU/Linux' { linux /vmlinuz-linux-lts }\n",
    'grub/x86_64-efi/normal.mod': 'GRUB 2.14 module\n',
    'grub/grubenv': '# GRUB Environment Block\nsaved_entry=0\n',
}

# /boot after a kernel update: the kernel and its initramfs replaced by files of
# the same size, a second kernel added, GRUB's configuration listing it and its
# environment block changed, and the microcode removed.
BOOT_AFTER_UPDATE = {
    'vmlinuz-linux-lts': 'kernel 6.12.61\n',
    'initramfs-linux-lts.img': 'initramfs of 6.12.61\n',
    'vmlinuz-linux': 'kernel 6.18.1\n',
    'initramfs-linux.img': 'initramfs of 6.18.1\n',
    'grub/grub.cfg': "menuentry 'Ditana GNU/Linux' { linux /vmlinuz-linux-lts }\n"
                     "menuentry 'Ditana GNU/Linux, linux' { linux /vmlinuz-linux }\n",
    'grub/x86_64-efi/normal.mod': 'GRUB 2.14 module\n',
    'grub/grubenv': '# GRUB Environment Block\nsaved_entry=1\n',
}

# The EFI system partition, mounted at /boot/efi, before and after the update.
EFI_AT_SNAPSHOT = {
    'EFI/Ditana/grubx64.efi': 'GRUB 2.14 core\n',
    'EFI/BOOT/BOOTX64.EFI': 'GRUB 2.14 fallback\n',
}
EFI_AFTER_UPDATE = {
    'EFI/Ditana/grubx64.efi': 'GRUB 2.14 core, installed again\n',
    'EFI/BOOT/BOOTX64.EFI': 'GRUB 2.14 fallback\n',
    'EFI/Other/bootx64.efi': 'the bootloader of another system\n',
}

# The stand-in for btrfs: «btrfs subvolume show PATH» for the subvolumes of the
# scenario, keyed by their real path, in the format of btrfs-progs 7.3, down to
# the tabs; for any other path what btrfs-progs writes for one on another file
# system, and status 1. It refuses any other call with status 2 and logs it.
BTRFS_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

args = sys.argv[1:]
with open(os.environ["STUB_BOOT_SCENARIO"]) as f:
    subvolumes = json.load(f)["subvolumes"]
if len(args) != 3 or args[:2] != ["subvolume", "show"]:
    with open(os.environ["STUB_BOOT_STRAY"], "a") as f:
        f.write(json.dumps(["btrfs"] + args) + "\n")
    print(f"stand-in btrfs: unexpected arguments {args}", file=sys.stderr)
    sys.exit(2)
subvolume = subvolumes.get(os.path.realpath(args[2]))
if subvolume is None:
    print(f"ERROR: not a btrfs filesystem: {args[2]}", file=sys.stderr)
    sys.exit(1)
print(subvolume["path"])
print(f"\tName: \t\t\t{os.path.basename(subvolume['path'])}")
print(f"\tUUID: \t\t\t{subvolume['uuid']}")
print(f"\tParent UUID: \t\t{subvolume['parent']}")
print("\tReceived UUID: \t\t-")
print("\tCreation time: \t\t2026-12-10 09:00:00 +0100")
print("\tSubvolume ID: \t\t256")
print("\tGeneration: \t\t25")
print("\tGen at creation: \t9")
print("\tParent ID: \t\t5")
print("\tTop level ID: \t\t5")
print("\tFlags: \t\t\t-")
print("\tSend transid: \t\t0")
print("\tSend time: \t\t-")
print("\tReceive transid: \t0")
print("\tReceive time: \t\t-")
print("\tSnapshot(s):")
print("\tQuota group:\t\tn/a")
'''

# The stand-in for mountpoint: «mountpoint -q PATH» succeeds for the mount
# points of the scenario, keyed by their real path, and fails with the status
# of mountpoint for a directory that is none. It refuses any other call with
# status 2 and logs it.
MOUNTPOINT_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

args = sys.argv[1:]
with open(os.environ["STUB_BOOT_SCENARIO"]) as f:
    mounts = json.load(f)["mounts"]
if len(args) != 2 or args[0] != "-q":
    with open(os.environ["STUB_BOOT_STRAY"], "a") as f:
        f.write(json.dumps(["mountpoint"] + args) + "\n")
    print(f"stand-in mountpoint: unexpected arguments {args}", file=sys.stderr)
    sys.exit(2)
sys.exit(0 if os.path.realpath(args[1]) in mounts else 32)
'''

# The stand-in for rsync: it runs the real rsync, and where the scenario names a
# directory in fails_into and the destination, the last argument, lies below
# it, fails afterwards with status 11, an error of file I/O, as when the disk
# fills up halfway.
RSYNC_STAND_IN = r'''#!PYTHON -IS
import json, os, subprocess, sys

args = sys.argv[1:]
status = subprocess.run(["REAL_RSYNC"] + args).returncode
with open(os.environ["STUB_BOOT_SCENARIO"]) as f:
    fails_into = json.load(f)["fails_into"]
destination = os.path.realpath(args[-1]) if args else ""
if fails_into and (destination == fails_into or destination.startswith(fails_into + "/")):
    sys.exit(11)
sys.exit(status)
'''

# The stand-in for systemd-cat: «systemd-cat -t IDENTIFIER -p PRIORITY» writes
# the identifier, the priority and each line it reads to STUB_BOOT_JOURNAL, as
# one JSON array per line. Where the scenario has no journal, as the rescue
# system of the installation medium has none, it fails as systemd-cat does
# there, saying so on stderr. It refuses any other call with status 2 and logs
# it.
SYSTEMD_CAT_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

args = sys.argv[1:]
if len(args) != 4 or args[0] != "-t" or args[2] != "-p":
    with open(os.environ["STUB_BOOT_STRAY"], "a") as f:
        f.write(json.dumps(["systemd-cat"] + args) + "\n")
    print(f"stand-in systemd-cat: unexpected arguments {args}", file=sys.stderr)
    sys.exit(2)
with open(os.environ["STUB_BOOT_SCENARIO"]) as f:
    if not json.load(f)["journal"]:
        print("Failed to create stream fd: No such file or directory", file=sys.stderr)
        sys.exit(1)
with open(os.environ["STUB_BOOT_JOURNAL"], "a") as f:
    for line in sys.stdin.read().splitlines():
        f.write(json.dumps([args[1], args[3], line]) + "\n")
'''

# The stand-in for /usr/lib/ditana/notify-desktop, below the root of the
# system: it writes its arguments to STUB_BOOT_NOTIFICATIONS, as one JSON array
# per call, and ends with 1, without a word, as where the notification did
# not reach anyone. Every check of a hook that shows a notification thereby
# shows as well that the status of the hook does not depend on it.
NOTIFY_DESKTOP_BOOT_STAND_IN = r'''#!PYTHON -IS
import json, os, sys

with open(os.environ["STUB_BOOT_NOTIFICATIONS"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
sys.exit(1)
'''


def put_tree(path, files):
    """Writes FILES, a map of paths relative to PATH to their content, below PATH."""
    for name, content in files.items():
        write_file(os.path.join(path, name), content)


def boot_system(workdir):
    """A system on btrfs with /boot on a partition of its own, in a new directory below WORKDIR, as the hooks find it after a snapshot.

    Returns its paths: "base", the directory; "root", its root, which holds
    /boot as BOOT_AT_SNAPSHOT has it, with the symlink vmlinuz to
    vmlinuz-linux-lts and the empty lost+found of ext4 with the mode 0700, the
    EFI system partition at /boot/efi as EFI_AT_SNAPSHOT has it, the backup
    hook of the repository at its place in /etc, which the restore hook runs,
    and the stand-in for notify-desktop at its place in /usr/lib/ditana;
    "boot", its /boot; "top", the top level of its btrfs file system; and
    "snapshots", where Timeshift keeps the snapshots there.
    """
    base = tempfile.mkdtemp(dir=workdir)
    system = {"base": base, "root": os.path.join(base, "root"), "top": os.path.join(base, "top")}
    system["boot"] = os.path.join(system["root"], "boot")
    system["snapshots"] = os.path.join(system["top"], "timeshift-btrfs", "snapshots")
    put_tree(system["boot"], BOOT_AT_SNAPSHOT)
    os.symlink("vmlinuz-linux-lts", os.path.join(system["boot"], "vmlinuz"))
    os.mkdir(os.path.join(system["boot"], "lost+found"))
    os.chmod(os.path.join(system["boot"], "lost+found"), 0o700)
    put_tree(os.path.join(system["boot"], "efi"), EFI_AT_SNAPSHOT)
    hook = os.path.join(system["root"], TIMESHIFT_BACKUP_HOOK.lstrip("/"))
    os.makedirs(os.path.dirname(hook))
    os.symlink(os.path.abspath(repo_path(TIMESHIFT_BACKUP_HOOK)), hook)
    notify = os.path.join(system["root"], NOTIFY_DESKTOP.lstrip("/"))
    write_file(notify, NOTIFY_DESKTOP_BOOT_STAND_IN.replace("PYTHON", sys.executable, 1))
    os.chmod(notify, 0o755)
    os.makedirs(system["snapshots"])
    return system


def snapshot_dir(system, name, rsync_mode=False):
    """The directory of the snapshot NAME of SYSTEM, created with its subvolume @ in timeshift-btrfs/snapshots, or with localhost/ in timeshift/snapshots as in rsync mode."""
    if rsync_mode:
        path = os.path.join(system["base"], "timeshift", "snapshots", name)
        os.makedirs(os.path.join(path, "localhost"), exist_ok=True)
    else:
        path = os.path.join(system["snapshots"], name)
        os.makedirs(os.path.join(path, "@"), exist_ok=True)
    return path


def boot_tree(path):
    """tree_state() of the /boot at PATH, or of a copy of it, without the EFI system partition."""
    return {name: entry for name, entry in tree_state(path).items() if name != "efi" and not name.startswith("efi/")}


def tree_difference(got, expected):
    """The paths in which the tree_state() GOT differs from EXPECTED: missing, added, or of another type, mode or content."""
    return sorted(path for path in set(got) | set(expected) if got.get(path) != expected.get(path))


def boot_hook_run(hook, system, snapshot, subvolumes, mounts=("boot", "boot/efi"), fails_into=None,
                  has_journal=True):
    """Runs HOOK, TIMESHIFT_BACKUP_HOOK or TIMESHIFT_RESTORE_HOOK of the repository, for SYSTEM from boot_system(), as Timeshift runs it through run-parts.

    TS_SNAPSHOT_PATH is SNAPSHOT, and stays unset where SNAPSHOT is None, as
    for the restore hooks of rsync mode. DITANA_ROOT is the root of SYSTEM.
    SUBVOLUMES maps a path to the UUID and the parent UUID of the subvolume
    there, as the stand-in for btrfs reports them, and MOUNTS names the paths
    below the root that the stand-in for mountpoint reports as mount points.
    Where FAILS_INTO is set, rsync fails after doing its work wherever its
    destination lies below FAILS_INTO. Where HAS_JOURNAL is not set, there is
    no journal, and systemd-cat fails as it does in the rescue system of the
    installation medium.

    Returns the exit status, stdout, stderr, the calls that a stand-in
    refused, "notifications", the arguments of each call of notify-desktop,
    and "journal", the identifier, the priority and the text of each line
    written to the journal; or None where the hook did not end within
    BOOT_HOOK_TIMEOUT seconds. A hook that cannot be started, as one that is
    not executable, ends with 126, as in a shell, and says why on stderr.
    """
    base = system["base"]
    bin_dir = os.path.join(base, "bin")
    if not os.path.isdir(bin_dir):
        os.mkdir(bin_dir)
        for name, source in (("btrfs", BTRFS_STAND_IN), ("mountpoint", MOUNTPOINT_STAND_IN),
                             ("rsync", RSYNC_STAND_IN.replace("REAL_RSYNC", shutil.which("rsync"), 1)),
                             ("systemd-cat", SYSTEMD_CAT_STAND_IN)):
            write_file(os.path.join(bin_dir, name), source.replace("PYTHON", sys.executable, 1))
            os.chmod(os.path.join(bin_dir, name), 0o755)
        for tool in BOOT_HOOK_TOOLS:
            os.symlink(shutil.which(tool), os.path.join(bin_dir, tool))
    scenario = os.path.join(base, "scenario.json")
    stray = os.path.join(base, "stray.log")
    journal = os.path.join(base, "journal.log")
    notifications = os.path.join(base, "notifications.log")
    for log in (stray, journal, notifications):
        if os.path.exists(log):
            os.remove(log)

    def shown(path):
        return os.path.relpath(path, system["top"]) if path.startswith(system["top"] + "/") else "@"

    write_file(scenario, json.dumps({
        "subvolumes": {os.path.realpath(path): {"path": shown(path), "uuid": uuid, "parent": parent}
                       for path, (uuid, parent) in subvolumes.items()},
        "mounts": [os.path.realpath(os.path.join(system["root"], mount)) for mount in mounts],
        "fails_into": os.path.realpath(fails_into) if fails_into else None,
        "journal": has_journal,
    }))
    env = {"PATH": bin_dir, "DITANA_ROOT": system["root"], "STUB_BOOT_SCENARIO": scenario,
           "STUB_BOOT_STRAY": stray, "STUB_BOOT_JOURNAL": journal, "STUB_BOOT_NOTIFICATIONS": notifications}
    if snapshot is not None:
        env["TS_SNAPSHOT_PATH"] = snapshot
    try:
        res = subprocess.run([os.path.abspath(repo_path(hook))], env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=BOOT_HOOK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    except OSError as e:
        return {"status": 126, "stdout": "", "stderr": f"cannot start {hook}: {e}", "stray": [],
                "notifications": [], "journal": []}
    return {"status": res.returncode, "stdout": res.stdout, "stderr": res.stderr,
            "stray": [json.loads(line) for line in read_lines(stray)],
            "notifications": [json.loads(line) for line in read_lines(notifications)],
            "journal": [json.loads(line) for line in read_lines(journal)]}


def mako_lines(title, text):
    """The lines of a notification with TITLE and TEXT as mako shows them by default, or more of them: a line breaks at a blank, unless what follows the blank begins with / or with a mark that Pango keeps on the line before, by rule LB13 of UAX #14, and within a word only where the word is longer than a line.

    Pango breaks a line at those blanks, and also after / and after a hyphen
    within a word, so that it never needs more lines than this: a text that
    fits here fits in mako. A line break in TEXT begins a line of its own.
    """
    lines = []
    for paragraph in (title, *text.split("\n")):
        glued = re.sub(r" (?=[/)\]}!,.:;?])", "\u00a0", paragraph)
        wrapped = textwrap.wrap(glued, width=MAKO_COLUMNS, break_on_hyphens=False) or [""]
        lines += [line.replace("\u00a0", " ") for line in wrapped]
    return lines


def boot_alert_faults(run, alert, action, has_journal=True):
    """What is wrong with what RUN, a run of a hook, showed on the desktops and wrote to the journal, where it is to tell the user at the desktop of a line of the priority ALERT, err or warning, beginning with what to do, ACTION, or nothing where ALERT is None.

    The line is the last one the hook said, on stderr for err and on stdout
    for warning, without the name of the hook in front of it. Where the run
    HAS_JOURNAL, it is to be the last line in the journal, written with that
    priority as ditana-boot; every line in the journal is to be written as
    ditana-boot. The one notification of the run begins with ACTION and
    points to BOOT_HOOK_JOURNAL for the line, all of it within what mako
    shows: the line itself would not fit there.
    """
    if alert is None:
        faults = []
        if run["notifications"]:
            faults.append(f"showed the notifications {run['notifications']!r}, although it had nothing to tell")
        if run["journal"]:
            faults.append(f"wrote {run['journal']!r} to the journal, although it had nothing to tell")
        return faults
    said = (run["stderr"] if alert == "err" else run["stdout"]).splitlines()
    line = said[-1].removeprefix(f"{BOOT_HOOK_IDENTIFIER}: ") if said else ""
    faults = []
    if len(run["notifications"]) != 1 or run["notifications"][0][:1] != [BOOT_HOOK_TITLE]:
        faults.append(f"showed the notifications {run['notifications']!r}; expected one, titled {BOOT_HOOK_TITLE!r}")
    else:
        text = run["notifications"][0][-1]
        if not text.startswith(action):
            faults.append(f"showed the notification {text!r}, which does not begin with what to do, {action!r}")
        if BOOT_HOOK_JOURNAL not in text:
            faults.append(f"showed the notification {text!r}, which does not point to {BOOT_HOOK_JOURNAL} for the "
                          f"whole line")
        shown = mako_lines(BOOT_HOOK_TITLE, text)
        if len(shown) > MAKO_LINES:
            faults.append(f"showed the notification {text!r}, which takes the lines {shown!r} in mako, more than the "
                          f"{MAKO_LINES} it shows")
    if has_journal and run["journal"][-1:] != [[BOOT_HOOK_IDENTIFIER, alert, line]]:
        faults.append(f"wrote {run['journal']!r} to the journal; expected {line!r} last, as {BOOT_HOOK_IDENTIFIER} "
                      f"with the priority {alert}")
    if any(entry[0] != BOOT_HOOK_IDENTIFIER for entry in run["journal"]):
        faults.append(f"wrote {run['journal']!r} to the journal, not all of it as {BOOT_HOOK_IDENTIFIER}")
    return faults


def expect_boot_run(label, run, out_errors, status=0, alert=None, action=None, has_journal=True):
    """Whether RUN, a run of a hook that LABEL describes, ended with STATUS, called no stand-in in a way it refuses, wrote nothing to stderr where STATUS is 0 and something where it is not, and told the user at the desktop of its last line, with the priority ALERT, beginning with ACTION, as boot_alert_faults() has it, or nothing at all where ALERT is None, reporting each of those that it did not.

    A run that goes as it should has nothing to tell the user, and shows no
    notification.
    """
    if run is None:
        out_errors.append(f"❌ {label}: did not end within {BOOT_HOOK_TIMEOUT} s.")
        return False
    faults = []
    if run["status"] != status:
        faults.append(f"ended with status {run['status']}, expected {status}")
    if status == 0 and run["stderr"]:
        faults.append(f"wrote {run['stderr']!r} to stderr, although nothing failed")
    if status != 0 and not run["stderr"]:
        faults.append("said nothing on stderr about what failed")
    if run["stray"]:
        faults.append(f"called {run['stray']!r}, which no hook is to call")
    faults += boot_alert_faults(run, alert, action, has_journal)
    for fault in faults:
        out_errors.append(f"❌ {label}: {fault}; it printed {run['stdout']!r}.")
    return not faults


def boot_restore_system(workdir, out_errors, with_copy=True):
    """A system just after Timeshift restored RESTORED_SNAPSHOT, taken before a kernel update, and the subvolumes for boot_hook_run().

    The restored snapshot holds a copy of /boot as it was then, taken by the
    backup hook, where WITH_COPY is set, and the older snapshot a copy of an
    older /boot. /boot holds BOOT_AFTER_UPDATE, where the kernel and the
    initramfs that replaced those of the snapshot keep their size and their
    time of modification, as a file rewritten within the second does, and
    the EFI system partition EFI_AFTER_UPDATE. Timeshift has moved the
    subvolume mounted at / into BEFORE_RESTORING and put a snapshot of the
    restored @ in its place at the top level.

    Returns the system, the directories of the restored snapshot and of
    "Before restoring ...", and the subvolumes, or None where the backup
    hook failed to take the copy, which it reports to OUT_ERRORS.
    """
    system = boot_system(workdir)
    older = snapshot_dir(system, OLDER_SNAPSHOT)
    put_tree(os.path.join(older, "boot"), {"vmlinuz-linux-lts": "kernel 6.12.50\n"})
    restored = snapshot_dir(system, RESTORED_SNAPSHOT)
    if with_copy:
        run = boot_hook_run(TIMESHIFT_BACKUP_HOOK, system, restored, {})
        if not expect_boot_run("backup hook, taking the snapshot that the restore hook is checked with", run,
                               out_errors):
            return None
    taken = {name: os.stat(os.path.join(system["boot"], name)) for name in BOOT_AT_SNAPSHOT}
    for name in set(BOOT_AT_SNAPSHOT) - set(BOOT_AFTER_UPDATE):
        os.remove(os.path.join(system["boot"], name))
    put_tree(system["boot"], BOOT_AFTER_UPDATE)
    for name in ("vmlinuz-linux-lts", "initramfs-linux-lts.img"):
        os.utime(os.path.join(system["boot"], name), ns=(taken[name].st_atime_ns, taken[name].st_mtime_ns))
    put_tree(os.path.join(system["boot"], "efi"), EFI_AFTER_UPDATE)
    before = snapshot_dir(system, BEFORE_RESTORING)
    os.makedirs(os.path.join(system["top"], "@"))
    subvolumes = {
        system["root"]: (SYSTEM_UUID, "-"),
        os.path.join(before, "@"): (SYSTEM_UUID, "-"),
        os.path.join(older, "@"): (OLDER_UUID, SYSTEM_UUID),
        os.path.join(restored, "@"): (RESTORED_UUID, SYSTEM_UUID),
        os.path.join(system["top"], "@"): (NEXT_UUID, RESTORED_UUID),
    }
    return system, restored, before, subvolumes


def check_timeshift_boot_setting(all_settings, out_errors):
    """configure-automatic-snapshots-btrfs-boot ships both hooks and every program under /usr/lib/ditana/ that they name, notify-desktop among them, by default exactly where Timeshift runs in btrfs mode: with configure-automatic-snapshots and btrfs-filesystem.

    In btrfs mode Timeshift snapshots the subvolume @ alone, and /boot is a
    partition of its own, so that a restore across a kernel update leaves a
    kernel that finds no modules unless the hooks copy /boot. On ext4 and
    xfs Timeshift runs in rsync mode and copies /boot along with the rest,
    and ZFS takes snapshots of its own instead of Timeshift. Without
    notify-desktop a hook would say "No such file or directory" in a
    terminal that nobody sees, and nobody at the desktop would learn that a
    restore may have left a system that does not start.
    """
    setting = next((s for s in all_settings if s.get('name') == TIMESHIFT_BOOT_SETTING), None)
    if setting is None:
        out_errors.append(f"❌ No setting is named {TIMESHIFT_BOOT_SETTING}, which ships the Timeshift hooks that copy "
                          f"/boot into each btrfs snapshot and write it back at its restore.")
        return
    hooks = (TIMESHIFT_BACKUP_HOOK, TIMESHIFT_RESTORE_HOOK)
    named = set()
    for hook in hooks:
        with open(repo_path(hook)) as f:
            # The hooks call the programs as "$root/usr/lib/ditana/...", and their
            # comments name them at the end of a sentence as well: a name ends
            # before a dot.
            named |= set(re.findall(r"/usr/lib/ditana/[\w.+-]*[\w+-]", f.read()))
    missing = [path for path in (*hooks, *sorted(named | {NOTIFY_DESKTOP})) if path not in setting.get('files', [])]
    if missing:
        out_errors.append(f"❌ Setting '{TIMESHIFT_BOOT_SETTING}' does not ship {', '.join(missing)}.")
    default = setting.get('default-value')
    conjuncts = sorted(part.strip() for part in default[1:-1].split(" AND ")) if is_backtick_code(default) else None
    if conjuncts != ["btrfs-filesystem", "configure-automatic-snapshots"]:
        out_errors.append(f"❌ Setting '{TIMESHIFT_BOOT_SETTING}' has the default-value {default!r}; expected "
                          f"`configure-automatic-snapshots AND btrfs-filesystem`, where Timeshift runs in btrfs "
                          f"mode.")


def check_timeshift_hook_names(all_settings, out_errors):
    """Every file that a setting ships into a hook directory of Timeshift has a name that run-parts runs, right in that directory, and is executable.

    Timeshift runs its hooks through run-parts, which silently passes over a
    file whose name holds anything but letters, digits, underscores and
    hyphens, such as the dot of ditana-boot.sh, as well as a file that is not
    executable, and runs nothing in a directory below. Such
    a hook would never run, and nothing would show it until a restore
    across a kernel update left a system that does not start. The installer
    copies a file with the mode it has in the repository.
    """
    for s in all_settings:
        for target in s.get('files', []):
            directory = next((d for d in TIMESHIFT_HOOK_DIRS if target.startswith(d)), None)
            if directory is None:
                continue
            name = target[len(directory):]
            if not RUN_PARTS_NAME_RE.fullmatch(name):
                out_errors.append(f"❌ Setting '{s.get('name')}' ships {target}, which run-parts passes over: only "
                                  f"letters, digits, underscores and hyphens make a name that it runs, right in "
                                  f"{directory}.")
            path = repo_path(target)
            if os.path.isfile(path) and not os.stat(path).st_mode & stat.S_IXUSR:
                out_errors.append(f"❌ Setting '{s.get('name')}' ships {target}, which is not executable, so that "
                                  f"run-parts passes over it: chmod 0755 {path}.")


def check_boot_copy(workdir, out_errors):
    """After a btrfs snapshot, the backup hook copies /boot into it as "boot", beside @: every file with its content and mode, the symlinks and the empty lost+found, and nothing of the EFI system partition at /boot/efi.

    The restore hook writes /boot back from this copy, so that whatever the
    copy lacks would be missing from /boot after a restore. The EFI system
    partition stays out: it may hold the bootloaders of other systems, and a
    kernel update leaves it alone. Nothing else stays in the snapshot, the
    copy under the name it is written to first least of all. With nothing to
    tell, the hook shows no notification and writes nothing to the journal.
    """
    system = boot_system(workdir)
    snapshot = snapshot_dir(system, RESTORED_SNAPSHOT)
    run = boot_hook_run(TIMESHIFT_BACKUP_HOOK, system, snapshot, {})
    if not expect_boot_run("backup hook, after a btrfs snapshot", run, out_errors):
        return
    if sorted(os.listdir(snapshot)) != ["@", "boot"]:
        out_errors.append(f"❌ backup hook, after a btrfs snapshot: left {sorted(os.listdir(snapshot))!r} in the "
                          f"snapshot; expected @ and the copy, boot.")
        return
    differing = tree_difference(tree_state(os.path.join(snapshot, "boot")), boot_tree(system["boot"]))
    if differing:
        out_errors.append(f"❌ backup hook, after a btrfs snapshot: the copy differs from /boot without the EFI "
                          f"system partition in {differing!r}.")


def check_boot_copy_rsync_mode(workdir, out_errors):
    """The backup hook writes nothing for a snapshot without @, as Timeshift takes one in rsync mode, nor where no snapshot is named, and ends with 0.

    In rsync mode, which Timeshift uses on ext4 and xfs, the snapshot holds
    /boot along with the rest of the system, in localhost/.
    """
    system = boot_system(workdir)
    rsync_snapshot = snapshot_dir(system, RESTORED_SNAPSHOT, rsync_mode=True)
    for label, snapshot in (("an rsync snapshot", rsync_snapshot), ("TS_SNAPSHOT_PATH unset", None),
                            ("TS_SNAPSHOT_PATH empty", "")):
        state = tree_state(system["base"])
        run = boot_hook_run(TIMESHIFT_BACKUP_HOOK, system, snapshot, {})
        changed = [path for path in tree_difference(tree_state(system["base"]), state)
                   if path.split("/")[0] not in ("bin", "scenario.json")]
        if expect_boot_run(f"backup hook, {label}", run, out_errors) and changed:
            out_errors.append(f"❌ backup hook, {label}: changed {changed!r}; expected it to do nothing.")


def check_boot_copy_boot_in_root(workdir, out_errors):
    """Where /boot is no mount point of its own, the backup hook writes nothing and ends with 0: the snapshot of @ holds /boot already."""
    system = boot_system(workdir)
    snapshot = snapshot_dir(system, RESTORED_SNAPSHOT)
    run = boot_hook_run(TIMESHIFT_BACKUP_HOOK, system, snapshot, {}, mounts=())
    if expect_boot_run("backup hook, /boot in @", run, out_errors) and os.listdir(snapshot) != ["@"]:
        out_errors.append(f"❌ backup hook, /boot in @: left {sorted(os.listdir(snapshot))!r} in the snapshot; "
                          f"expected @ alone.")


def check_boot_copy_cut_short(workdir, out_errors):
    """A copy that rsync cannot complete, as when the disk fills up halfway, leaves no copy in the snapshot under either name, and the backup hook ends with 1 and a line on stderr, which it writes to the journal as well, with a notification that says to make room on the disk and take a new snapshot.

    A partial copy taken for a whole one would have the restore write back a
    /boot that lacks a kernel or an initramfs; where the copy is missing,
    the restore leaves /boot as it is. Timeshift shows the line on stderr in
    a terminal at most and writes it to no log, so that whoever took the
    snapshot from Timeshift's window, or on a schedule, would otherwise learn
    of it only once restoring the snapshot has left a system that does not
    start. The notification has to say what to do: Timeshift reports right
    after it that the snapshot is saved.
    """
    system = boot_system(workdir)
    snapshot = snapshot_dir(system, RESTORED_SNAPSHOT)
    run = boot_hook_run(TIMESHIFT_BACKUP_HOOK, system, snapshot, {}, fails_into=snapshot)
    if expect_boot_run("backup hook, rsync failing", run, out_errors, status=1, alert="err",
                       action=BOOT_ACTION_SNAPSHOT) and os.listdir(snapshot) != ["@"]:
        out_errors.append(f"❌ backup hook, rsync failing: left {sorted(os.listdir(snapshot))!r} in the snapshot; "
                          f"expected @ alone.")


def check_boot_restore(workdir, out_errors):
    """A restore writes /boot back as it was when the snapshot was taken, leaves the EFI system partition alone, and copies the /boot it overwrites into "Before restoring ...".

    A kernel that came after the snapshot is gone, a file changed since is as
    it was, also where its size and its time of modification are the same
    as then, and a file removed since is back. The EFI system partition at
    /boot/efi keeps what it holds: it may hold the bootloaders of other
    systems. Timeshift runs no backup hooks for "Before restoring ...", so
    the restore hook copies the /boot it overwrites there, as the backup
    hook does, and undoing the restore brings back the kernel whose modules
    are in that snapshot. A restore that goes as it should shows no
    notification and writes nothing to the journal.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    overwritten = boot_tree(system["boot"])
    efi = tree_state(os.path.join(system["boot"], "efi"))
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
    if not expect_boot_run("restore hook", run, out_errors):
        return
    differing = tree_difference(boot_tree(system["boot"]), tree_state(os.path.join(restored, "boot")))
    if differing:
        out_errors.append(f"❌ restore hook: /boot differs from what it was when the snapshot was taken in "
                          f"{differing!r}.")
    if tree_state(os.path.join(system["boot"], "efi")) != efi:
        out_errors.append("❌ restore hook: changed the EFI system partition at /boot/efi.")
    if sorted(os.listdir(before)) != ["@", "boot"]:
        out_errors.append(f"❌ restore hook: \"Before restoring ...\" holds {sorted(os.listdir(before))!r}; expected "
                          f"@ and the copy of the /boot that the restore overwrote.")
    else:
        differing = tree_difference(tree_state(os.path.join(before, "boot")), overwritten)
        if differing:
            out_errors.append(f"❌ restore hook: the copy in \"Before restoring ...\" differs from the /boot that the "
                              f"restore overwrote, without the EFI system partition, in {differing!r}.")


def check_boot_restore_without_copy(workdir, out_errors):
    """A snapshot without a copy of /boot, as one taken before the hooks were installed, leaves /boot as it is, with 0 and a line saying so, which the hook writes to the journal as a warning, with a notification that says to use the rescue system should the system not start; "Before restoring ..." gets its copy all the same.

    What /boot held then is lost. Where the restored system finds no modules
    for the kernel in /boot, the rescue system of the installation medium
    repairs it from Ditana 0.9.5 on, while an older medium offers a restore
    and a shell there. Whoever restored from Timeshift's window would see
    nothing of the line, which Timeshift shows in a terminal at most, and
    would find out after the reboot, in emergency mode. "Before restoring
    ..." holds the system whose kernel is in /boot now, and its copy brings
    that kernel back when it is restored in turn, whatever /boot holds by
    then.
    """
    made = boot_restore_system(workdir, out_errors, with_copy=False)
    if made is None:
        return
    system, restored, before, subvolumes = made
    current = tree_state(system["boot"])
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
    if not expect_boot_run("restore hook, snapshot without a copy", run, out_errors, alert="warning",
                           action=BOOT_ACTION_RESCUE):
        return
    if tree_state(system["boot"]) != current:
        out_errors.append(f"❌ restore hook, snapshot without a copy: changed /boot in "
                          f"{tree_difference(tree_state(system['boot']), current)!r}; expected it to leave /boot as "
                          f"it is.")
    if not run["stdout"].strip():
        out_errors.append("❌ restore hook, snapshot without a copy: said nothing about leaving /boot as it is.")
    if tree_state(os.path.join(before, "boot")) != boot_tree(system["boot"]):
        out_errors.append("❌ restore hook, snapshot without a copy: \"Before restoring ...\" did not get the /boot "
                          "of the system it holds.")


def check_boot_restore_keeps_earlier_copy(workdir, out_errors):
    """Where "Before restoring ..." holds a copy of /boot already, the restore hook keeps that copy and writes /boot back all the same.

    Timeshift reuses that snapshot for a second restore before the next
    reboot: it deletes the @ that the first restore put in place, and the
    system mounted at / stays in "Before restoring ...". /boot then holds
    what the first restore wrote, which does not belong to that system,
    whereas the copy from the first restore does.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    put_tree(os.path.join(before, "boot"), {"vmlinuz-linux-lts": "kernel 6.12.61, copied at the first restore\n"})
    kept = tree_state(os.path.join(before, "boot"))
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
    if not expect_boot_run("restore hook, second restore before a reboot", run, out_errors):
        return
    if tree_state(os.path.join(before, "boot")) != kept:
        out_errors.append("❌ restore hook, second restore before a reboot: replaced the copy of /boot in \"Before "
                          "restoring ...\", which belongs to the system there, by what the first restore wrote.")
    if boot_tree(system["boot"]) != tree_state(os.path.join(restored, "boot")):
        out_errors.append("❌ restore hook, second restore before a reboot: did not write /boot back as it was when "
                          "the snapshot was taken.")


def check_boot_restore_undone(workdir, out_errors):
    """Undoing a restore before the next reboot, by restoring "Before restoring ..." itself, writes /boot back from the copy that the first restore put there, and leaves that snapshot as it is.

    Timeshift takes no new "Before restoring ..." then: it reuses the one
    that holds the system mounted at /, deletes the @ that the first restore
    put in place, and puts a snapshot of the @ of "Before restoring ..."
    there. /boot still holds what the first restore wrote: left as it is,
    the next boot would start that kernel with a @ that has no modules for
    it, and end in emergency mode.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    own_boot = boot_tree(system["boot"])
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
    if not expect_boot_run("restore hook, the restore that is undone", run, out_errors):
        return
    kept = tree_state(before)
    subvolumes[os.path.join(system["top"], "@")] = (NEXT_UUID, SYSTEM_UUID)
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, before, subvolumes)
    if not expect_boot_run("restore hook, restore undone before a reboot", run, out_errors):
        return
    differing = tree_difference(boot_tree(system["boot"]), own_boot)
    if differing:
        out_errors.append(f"❌ restore hook, restore undone before a reboot: /boot differs from what it was before the "
                          f"restore in {differing!r}.")
    differing = tree_difference(tree_state(before), kept)
    if differing:
        out_errors.append(f"❌ restore hook, restore undone before a reboot: changed \"Before restoring ...\" in "
                          f"{differing!r}.")


def check_boot_restore_other_system(workdir, out_errors):
    """Where no snapshot holds the subvolume mounted at /, the restore hook leaves /boot and the snapshots as they are, with 0 and a line saying so, and shows no notification.

    Timeshift restores the snapshots of another system as well, as one on
    another disk, and runs the restore hooks of the system that runs it,
    whose /boot does not belong to the system restored: Timeshift moves the
    @ of that other system into "Before restoring ...". The same holds where
    / is on no btrfs at all. The system that runs, which this /boot belongs
    to, was not restored, so the next reboot starts it as before, and there
    is nothing to warn of.
    """
    for label in ("another system", "/ on no btrfs"):
        made = boot_restore_system(workdir, out_errors)
        if made is None:
            return
        system, restored, before, subvolumes = made
        if label == "/ on no btrfs":
            del subvolumes[system["root"]]
        else:
            subvolumes[os.path.join(before, "@")] = (OTHER_UUID, "-")
        state = (tree_state(system["root"]), tree_state(system["top"]))
        run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
        if not expect_boot_run(f"restore hook, {label}", run, out_errors):
            continue
        if state != (tree_state(system["root"]), tree_state(system["top"])):
            out_errors.append(f"❌ restore hook, {label}: changed /boot or a snapshot; expected it to leave both as "
                              f"they are.")
        if not run["stdout"].strip():
            out_errors.append(f"❌ restore hook, {label}: said nothing about leaving /boot as it is.")


def check_boot_restore_rsync_mode(workdir, out_errors):
    """The restore hook does nothing and ends with 0 where Timeshift names no snapshot, as in rsync mode, for a snapshot without @, and where /boot is no mount point of its own.

    In rsync mode Timeshift restores /boot along with the rest of the system
    and runs the restore hooks without TS_SNAPSHOT_PATH; where /boot is in
    @, the restored @ holds it.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    rsync_snapshot = snapshot_dir(system, RESTORED_SNAPSHOT, rsync_mode=True)
    for label, snapshot, mounts in (("TS_SNAPSHOT_PATH unset", None, ("boot", "boot/efi")),
                                    ("TS_SNAPSHOT_PATH empty", "", ("boot", "boot/efi")),
                                    ("an rsync snapshot", rsync_snapshot, ("boot", "boot/efi")),
                                    ("/boot in @", restored, ())):
        state = (tree_state(system["root"]), tree_state(system["top"]))
        run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, snapshot, subvolumes, mounts=mounts)
        if expect_boot_run(f"restore hook, {label}", run, out_errors) and state != (tree_state(system["root"]),
                                                                                  tree_state(system["top"])):
            out_errors.append(f"❌ restore hook, {label}: changed /boot or a snapshot; expected it to do nothing.")


def check_boot_restore_failed_subvolume(workdir, out_errors):
    """Where the @ that starts next is no snapshot of the restored one, the restore hook leaves /boot as it is and ends with 1 and a line on stderr, and shows no notification; "Before restoring ..." gets its copy all the same.

    Timeshift goes on to its restore hooks also where it failed to put a
    snapshot of the restored @ in place, as when it could not delete the @
    of an earlier restore before the next reboot. /boot then belongs to the
    @ that starts next, or to none. Timeshift did not restore the system,
    and the notifications of the hook are for a /boot that it leaves as it
    is where Timeshift did.
    """
    for label, next_subvolume in (("no @ at the top level", None),
                                  ("@ a snapshot of another one", (NEXT_UUID, OLDER_UUID))):
        made = boot_restore_system(workdir, out_errors)
        if made is None:
            return
        system, restored, before, subvolumes = made
        if next_subvolume is None:
            os.rmdir(os.path.join(system["top"], "@"))
            del subvolumes[os.path.join(system["top"], "@")]
        else:
            subvolumes[os.path.join(system["top"], "@")] = next_subvolume
        current = tree_state(system["boot"])
        run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
        if not expect_boot_run(f"restore hook, {label}", run, out_errors, status=1):
            continue
        if tree_state(system["boot"]) != current:
            out_errors.append(f"❌ restore hook, {label}: changed /boot; expected it to leave /boot as it is.")
        if tree_state(os.path.join(before, "boot")) != boot_tree(system["boot"]):
            out_errors.append(f"❌ restore hook, {label}: \"Before restoring ...\" did not get the /boot of the "
                              f"system it holds.")


def check_boot_restore_copy_fails(workdir, out_errors):
    """Where the copy into "Before restoring ..." fails, as on a full disk, the restore hook leaves /boot as it is and no copy there under either name, and ends with 1 and a line on stderr that names the snapshot to restore once more, with the one notification of the restore, which says to make room on the disk and redo the restore before restarting.

    With /boot written back all the same, nothing would hold the /boot that
    belongs to "Before restoring ..." any more, and undoing the restore
    would leave its system with a kernel that finds no modules. The restored
    system may have no modules for the kernel in /boot either, and whoever
    restored from Timeshift's window has to learn of it before the reboot.
    The backup hook, which fails to make the copy, writes its own line to
    the journal but shows no notification: a restore shows one, and it is
    the one that says what to do.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    current = tree_state(system["boot"])
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes, fails_into=before)
    if not expect_boot_run("restore hook, copy into \"Before restoring ...\" failing", run, out_errors, status=1,
                           alert="err", action=BOOT_ACTION_RESTORE_AGAIN):
        return
    if os.listdir(before) != ["@"]:
        out_errors.append(f"❌ restore hook, copy into \"Before restoring ...\" failing: left "
                          f"{sorted(os.listdir(before))!r} there; expected @ alone.")
    if tree_state(system["boot"]) != current:
        out_errors.append(f"❌ restore hook, copy into \"Before restoring ...\" failing: changed /boot in "
                          f"{tree_difference(tree_state(system['boot']), current)!r}; expected it to leave /boot as "
                          f"it is.")
    if RESTORED_SNAPSHOT not in run["stderr"]:
        out_errors.append(f"❌ restore hook, copy into \"Before restoring ...\" failing: did not name the snapshot to "
                          f"restore once more, {RESTORED_SNAPSHOT}; it wrote {run['stderr']!r}.")


def check_boot_restore_again_after_failed_copy(workdir, out_errors):
    """Restoring the same snapshot again before the next reboot, once there is room for the copy that failed, puts the /boot of the system there into "Before restoring ..." and writes /boot back.

    This is what the hook asks for where the copy fails. Timeshift reuses
    "Before restoring ..." for the second restore, and the hook finds no
    copy there. What it copies is right only because the first restore left
    /boot as it was: had it written /boot back, "Before restoring ..." would
    now receive the kernel of the restored snapshot, whose modules it does
    not hold.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    own_boot = boot_tree(system["boot"])
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes, fails_into=before)
    if not expect_boot_run("restore hook, copy failing before the second restore", run, out_errors, status=1,
                           alert="err", action=BOOT_ACTION_RESTORE_AGAIN):
        return
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes)
    if not expect_boot_run("restore hook, second restore after a failed copy", run, out_errors):
        return
    differing = tree_difference(tree_state(os.path.join(before, "boot")), own_boot)
    if differing:
        out_errors.append(f"❌ restore hook, second restore after a failed copy: the copy in \"Before restoring ...\" "
                          f"differs from the /boot of the system there in {differing!r}.")
    differing = tree_difference(boot_tree(system["boot"]), tree_state(os.path.join(restored, "boot")))
    if differing:
        out_errors.append(f"❌ restore hook, second restore after a failed copy: /boot differs from what it was when "
                          f"the snapshot was taken in {differing!r}.")


def check_boot_restore_undone_after_failed_copy(workdir, out_errors):
    """Undoing a restore whose copy into "Before restoring ..." failed, instead of restoring the snapshot again, leaves /boot as it is, with 0, a line saying that /boot still belongs to that snapshot, and no notification, also while the disk is still full.

    The failed copy kept the first restore from writing /boot back, so that
    /boot still belongs to the system in "Before restoring ...": there is
    nothing to write back, nothing to copy that could fail, and nothing to
    warn of, as the next boot starts that system as it ran before. The
    warning for a snapshot without a copy, which "Before restoring ..." is
    then, would send whoever undid the restore to the rescue system for
    nothing.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    current = tree_state(system["boot"])
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes, fails_into=before)
    if not expect_boot_run("restore hook, copy failing before the restore is undone", run, out_errors, status=1,
                           alert="err", action=BOOT_ACTION_RESTORE_AGAIN):
        return
    subvolumes[os.path.join(system["top"], "@")] = (NEXT_UUID, SYSTEM_UUID)
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, before, subvolumes, fails_into=before)
    if not expect_boot_run("restore hook, restore undone after a failed copy", run, out_errors):
        return
    if tree_state(system["boot"]) != current:
        out_errors.append(f"❌ restore hook, restore undone after a failed copy: changed /boot in "
                          f"{tree_difference(tree_state(system['boot']), current)!r}; expected it to leave /boot as "
                          f"it is.")
    said = run["stdout"].strip()
    if not said:
        out_errors.append("❌ restore hook, restore undone after a failed copy: said nothing about leaving /boot as "
                          "it is.")
    elif BEFORE_RESTORING not in said or "rescue" in said:
        out_errors.append(f"❌ restore hook, restore undone after a failed copy: said {said!r}; expected a line that "
                          f"names {BEFORE_RESTORING}, which /boot still belongs to, and does not send to the rescue "
                          f"system.")


def check_boot_restore_write_fails(workdir, out_errors):
    """Where /boot cannot be written back, the restore hook ends with 1 and a line on stderr, which it writes to the journal as well, with a notification that says to use the rescue system should the system not start.

    /boot may hold parts of the kernel of the restored snapshot and parts of
    the one of the system that runs then, and the restored system may not
    start: whoever restored from Timeshift's window, who sees nothing of the
    line otherwise, has to learn of it before the reboot.
    """
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    run = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes, fails_into=system["boot"])
    expect_boot_run("restore hook, rsync failing on /boot", run, out_errors, status=1, alert="err",
                    action=BOOT_ACTION_RESCUE)


def check_boot_hooks_without_journal(workdir, out_errors):
    """Where there is no journal, as in the rescue system of the installation medium, a hook that cannot copy /boot or write it back says its line in the terminal alone, with nothing of systemd-cat, and ends with the same status.

    In the rescue system, which runs «timeshift --restore» inside the
    installed system, systemd-cat finds no journal, and says so after each
    line on stderr, which ends up in the terminal below the line of the hook.
    The stand-in for rsync fails without a word, so that every line in the
    terminal is to be one of the hook's own.
    """
    system = boot_system(workdir)
    snapshot = snapshot_dir(system, RESTORED_SNAPSHOT)
    backup = boot_hook_run(TIMESHIFT_BACKUP_HOOK, system, snapshot, {}, fails_into=snapshot, has_journal=False)
    made = boot_restore_system(workdir, out_errors)
    if made is None:
        return
    system, restored, before, subvolumes = made
    restore = boot_hook_run(TIMESHIFT_RESTORE_HOOK, system, restored, subvolumes, fails_into=before,
                            has_journal=False)
    for label, run, action in (("backup hook, rsync failing without a journal", backup, BOOT_ACTION_SNAPSHOT),
                               ("restore hook, copy into \"Before restoring ...\" failing without a journal", restore,
                                BOOT_ACTION_RESTORE_AGAIN)):
        if not expect_boot_run(label, run, out_errors, status=1, alert="err", action=action, has_journal=False):
            continue
        foreign = [line for line in (run["stdout"] + run["stderr"]).splitlines()
                   if not line.startswith(f"{BOOT_HOOK_IDENTIFIER}: ")]
        if foreign:
            out_errors.append(f"❌ {label}: wrote {foreign!r} to the terminal besides its own lines.")


def check_timeshift_boot_hooks(out_errors):
    if not shutil.which("rsync"):
        skip("rsync", "No rsync here: skipping the checks of the Timeshift hooks for /boot.", out_errors)
        return
    with tempfile.TemporaryDirectory() as workdir:
        check_boot_copy(workdir, out_errors)
        check_boot_copy_rsync_mode(workdir, out_errors)
        check_boot_copy_boot_in_root(workdir, out_errors)
        check_boot_copy_cut_short(workdir, out_errors)
        check_boot_restore(workdir, out_errors)
        check_boot_restore_without_copy(workdir, out_errors)
        check_boot_restore_keeps_earlier_copy(workdir, out_errors)
        check_boot_restore_undone(workdir, out_errors)
        check_boot_restore_other_system(workdir, out_errors)
        check_boot_restore_rsync_mode(workdir, out_errors)
        check_boot_restore_failed_subvolume(workdir, out_errors)
        check_boot_restore_copy_fails(workdir, out_errors)
        check_boot_restore_again_after_failed_copy(workdir, out_errors)
        check_boot_restore_undone_after_failed_copy(workdir, out_errors)
        check_boot_restore_write_fails(workdir, out_errors)
        check_boot_hooks_without_journal(workdir, out_errors)


print("🔍 Checking the Timeshift hooks that copy /boot into each btrfs snapshot and write it back at its restore...")
boot_hook_errors = []
check_timeshift_boot_setting(settings, boot_hook_errors)
check_timeshift_hook_names(settings, boot_hook_errors)
check_timeshift_boot_hooks(boot_hook_errors)
for line in boot_hook_errors:
    print(line)
if boot_hook_errors:
    errors = True

# ---------------------------------------------------------------------------

print("🔍 Checking for unreferenced files in 'folders/'...")
all_files_in_folders = set()
if os.path.isdir("folders"):
    for root, dirs, files in os.walk("folders"):
        for file in files:
            all_files_in_folders.add(os.path.join(root, file))

unreferenced = all_files_in_folders - referenced_files
if unreferenced:
    unreferenced =[f for f in unreferenced if not f.endswith('.gitkeep')]
    if unreferenced:
        print("❌ Found unreferenced files in 'folders/':")
        for f in sorted(unreferenced):
            print(f"   - {f}")
        errors = True

print(f"🔍 Checking that the skips {EXPECTED_SKIPS} expects took place...")
for name in stale_expected_skips(skipped_names):
    print(f"❌ {EXPECTED_SKIPS} expects the skip {name}, but no check skipped as {name}. In CI an expected skip "
          f"that does not take place is an error, so that no stale entry stays in the list: remove {name} from it.")
    errors = True

if errors:
    print("❌ Validation failed!")
    sys.exit(1)
else:
    print("✅ All checks passed successfully!")
