#!/usr/bin/env bash
# Test pipeline of the Ansible IaC (ansible/ and tests/iac/). Exit status is non-zero when
# any step fails; every step prints PASS/FAIL and a summary is printed at the end.
#
#   tests/iac/run.sh             static checks + contract + unit + Molecule (all scenarios)
#   tests/iac/run.sh static      static checks, contract and unit tests only (no container)
#   tests/iac/run.sh molecule    Molecule scenarios only
#   MOLECULE_SCENARIOS="failure" tests/iac/run.sh molecule
#
# Requirements: uv, docker (Molecule only), network access to PyPI/Galaxy the first time.
# Containers are named localai-molecule-*; Molecule destroys them and this script removes
# any leftover with that prefix on exit. Images are never removed.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
VENV="$HERE/.venv"
CACHE="$HERE/.cache"
MODE="${1:-all}"
SCENARIOS="${MOLECULE_SCENARIOS:-default failure}"

export LC_ALL=C.UTF-8 PYTHONWARNINGS=ignore ANSIBLE_DEPRECATION_WARNINGS=false NO_COLOR=1
export PATH="$VENV/bin:$PATH"
export ANSIBLE_COLLECTIONS_PATH="$REPO/ansible/collections:$CACHE/collections"

declare -a RESULTS=()
FAILED=0

step() {  # step NAME COMMAND...
    local name="$1"; shift
    local log="$CACHE/logs/${name// /_}.log"
    printf '==> %s\n' "$name"
    if "$@" >"$log" 2>&1; then
        RESULTS+=("PASS  $name")
    else
        RESULTS+=("FAIL  $name (log: ${log#"$REPO"/})")
        FAILED=1
        tail -n 40 "$log" 2>&1 | sed 's/^/    /' || true
    fi
}

cleanup_containers() {
    local names
    names="$(docker ps -a --filter 'name=^localai-molecule-' --format '{{.Names}}' 2>/dev/null || true)"
    if [[ -n "$names" ]]; then
        echo "removing leftover test containers: $names"
        # shellcheck disable=SC2086
        docker rm -f $names >/dev/null
    fi
}

setup() {
    mkdir -p "$CACHE/logs" "$CACHE/contract"
    if [[ ! -x "$VENV/bin/ansible-playbook" ]]; then
        uv venv -q -p 3.13 "$VENV"
        uv pip install -q -p "$VENV" -r "$HERE/requirements.txt"
    fi
    if [[ ! -d "$CACHE/collections/ansible_collections/community/docker" ]]; then
        ansible-galaxy collection install -p "$CACHE/collections" -r "$HERE/requirements.yml"
    fi
    # Build the wheel from a copy outside the repository: hatch honors the repository's
    # .gitignore, whose "models/" pattern would drop the local_ai_infra.models package.
    local src
    src="$(mktemp -d)"
    tar -C "$REPO" --exclude=./.git --exclude=./.venv --exclude=./tests --exclude=./ansible \
        --exclude=./docs --exclude=./dist --exclude='*/__pycache__' --exclude=./.mypy_cache \
        --exclude=./.ruff_cache --exclude=./.pytest_cache --exclude=./.gitignore \
        --exclude=./.coverage -cf - . | tar -C "$src" -xf -
    rm -rf "$CACHE/dist"
    (cd "$src" && uv build -q --wheel --out-dir "$CACHE/dist")
    rm -rf "$src"
    LOCALAI_WHEEL="$(ls "$CACHE"/dist/local_ai_infra-*.whl)"
    export LOCALAI_WHEEL
    # Interpreter with the built wheel: runs the tool's schema in the contract test.
    if [[ ! -x "$CACHE/toolvenv/bin/python" ]]; then
        uv venv -q -p 3.12 "$CACHE/toolvenv"
    fi
    uv pip install -q -p "$CACHE/toolvenv" --reinstall-package local-ai-infra "$LOCALAI_WHEEL"
}

static() {
    step "yamllint" yamllint -c "$REPO/ansible/.yamllint" "$REPO/ansible" "$HERE/molecule" "$HERE/contract" "$HERE/requirements.yml"
    step "ansible-lint (production profile, collection + playbooks)" \
        bash -c "cd '$REPO/ansible' && ansible-lint --nocolor"
    step "ansible-lint (production profile, molecule + contract)" \
        env ANSIBLE_VAULT_PASSWORD_FILE="$HERE/vault-test-password" \
        bash -c "cd '$HERE' && ansible-lint --nocolor -c .ansible-lint molecule/*/*.yml contract/*.yml"
    local playbook
    for playbook in "$REPO"/ansible/playbooks/*.yml; do
        step "syntax-check $(basename "$playbook")" \
            env ANSIBLE_CONFIG="$REPO/ansible/ansible.cfg" ansible-playbook --syntax-check \
            -i "$REPO/ansible/inventories/example/hosts.yml" "$playbook"
    done
    step "unit tests (filter plugin)" bash -c "cd '$HERE' && python -m pytest -c pytest.ini unit"
    step "contract (argument specs, negative cases, template vs tool schema)" \
        env ANSIBLE_CONFIG="$REPO/ansible/ansible.cfg" \
        LOCALAI_CONTRACT_OUT="$CACHE/contract" LOCALAI_TOOL_PYTHON="$CACHE/toolvenv/bin/python" \
        ansible-playbook --vault-password-file "$HERE/vault-test-password" \
        -i "$REPO/ansible/inventories/example/hosts.yml" "$HERE/contract/contract.yml"
    step "variable reference up to date" python "$HERE/gen_vars_doc.py" --check
}

no_secret_in() {  # the test secrets of the scenarios must never be printed
    ! grep -lE 'Molecule-Admin-Passphrase-7f3c9a|hf_moleculeFakeToken9d2e1b|Molecule-Chat-Passphrase-4b8e2d|Molecule-Smtp-Secret-3c7a1f|Molecule-Admin2-Passphrase-0c4e71|Molecule-Nvd-Key-5a9d03' "$@"
}

molecule_tests() {
    command -v docker >/dev/null || { RESULTS+=("FAIL  molecule: docker not found"); FAILED=1; return; }
    trap cleanup_containers EXIT
    local scenario
    for scenario in $SCENARIOS; do
        rm -rf "$CACHE/reports/$scenario"
        step "molecule test -s $scenario" bash -c "cd '$HERE' && molecule test -s '$scenario'"
        step "no secret in molecule output ($scenario)" no_secret_in "$CACHE/logs/molecule_test_-s_${scenario}.log"
    done
    if [[ -d "$CACHE/reports" ]]; then
        step "no secret in reports" bash -c "! grep -rlE 'Molecule-Admin-Passphrase-7f3c9a|hf_moleculeFakeToken9d2e1b|Molecule-Chat-Passphrase-4b8e2d|Molecule-Smtp-Secret-3c7a1f|Molecule-Admin2-Passphrase-0c4e71|Molecule-Nvd-Key-5a9d03' '$CACHE/reports'"
    fi
    cleanup_containers
}

setup
case "$MODE" in
    all) static; molecule_tests ;;
    static) static ;;
    molecule) molecule_tests ;;
    *) echo "usage: $0 [all|static|molecule]" >&2; exit 2 ;;
esac

echo
echo "Summary:"
printf '  %s\n' "${RESULTS[@]}"
passed=$(printf '%s\n' "${RESULTS[@]}" | grep -c '^PASS' || true)
echo "  $passed/${#RESULTS[@]} steps passed"
exit "$FAILED"
