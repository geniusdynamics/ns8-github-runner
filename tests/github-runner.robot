*** Settings ***
Library    SSHLibrary
Library    Collections
Library    OperatingSystem
Suite Teardown    Stop test fixtures

*** Variables ***
${MOCK_PORT}        18402
${MOCK_STATE}       /root/github-ci-mock-state.json
${MOCK_SCRIPT}      /root/ns8_github_mock.py
${MOCK_URL}         http://127.0.0.1:${MOCK_PORT}
${GOOD_PAT}         good-pat
${INSTALL_TOKEN}    install-token-1
${ENCODED_JIT}      TEST-ENCODED-JIT-CONFIG
${DEFAULT_LABELS}   self-hosted,linux,x64,ns8
${APP_KEY_FILE}     ${CURDIR}/fixtures/test_app_key.pem

*** Keywords ***
Run action
    [Arguments]    ${action}    ${data}={}
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/${action} --data '${data}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${action} failed: ${output}
    ${result} =    Evaluate    json.loads($output)    modules=json
    RETURN    ${result}

Action fails
    [Arguments]    ${action}    ${quoted_data}
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/${action} --data ${quoted_data}
    ...    return_rc=True
    Should Not Be Equal As Integers    ${rc}  0    ${action} unexpectedly succeeded: ${output}
    RETURN    ${output}

Configure
    [Arguments]    ${quoted_data}
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/configure-module --data ${quoted_data}
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    RETURN    ${output}

Get config
    ${result} =    Run action    get-configuration
    RETURN    ${result}

Module state
    [Arguments]    ${command}
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} ${command}
    ...    return_rc=True
    RETURN    ${output}    ${rc}

Mock GitHub is healthy
    ${output}  ${rc} =    Execute Command    curl -fsS --max-time 5 http://127.0.0.1:${MOCK_PORT}/health
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}

Mock state
    ${output}  ${rc} =    Execute Command    cat ${MOCK_STATE}
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    ${state} =    Evaluate    json.loads($output)    modules=json
    RETURN    ${state}

Stop runner service
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} systemctl --user stop github-runner.service
    ...    return_rc=True
    RETURN    ${output}    ${rc}

Fetch JIT manually
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'rm -f ephemeral.env && python3 "$AGENT_INSTALL_DIR/bin/fetch-jit-token.py"'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    RETURN    ${output}

Last error is authentication failure
    ${config} =    Get config
    Should Contain    ${config}[last_error]    HTTP 401    ${config}[last_error]

Configuration has runner labels
    [Arguments]    ${expected}
    ${config} =    Get config
    Should Be Equal    ${config}[runner_labels]    ${expected}

Stop test fixtures
    Run Keyword And Ignore Error    Execute Command    systemctl stop github-ci-mock
    Run Keyword And Ignore Error    Execute Command    systemctl reset-failed github-ci-mock
    Run Keyword And Ignore Error    Execute Command    rm -f ${MOCK_STATE} ${MOCK_SCRIPT}

*** Test Cases ***
Check if github-runner is installed correctly and starts unconfigured
    ${output}  ${rc} =    Execute Command    add-module ${IMAGE_URL} 1
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    ${data} =    Evaluate    ${output}
    Set Suite Variable    ${module_id}    ${data}[module_id]

    ${config} =    Get config
    Should Not Be True    ${config}[configured]
    Should Not Be True    ${config}[has_pat]
    Should Not Be True    ${config}[has_private_key]
    Should Be Equal    ${config}[auth_mode]    pat
    Should Be Equal    ${config}[runner_labels]    ${DEFAULT_LABELS}
    Should Be Equal    ${config}[job_memory_limit]    4g
    Should Be Equal    ${config}[job_cpu_limit]    2
    Should Be Equal As Integers    ${config}[shm_size_mb]    512
    Should Be Equal As Integers    ${config}[cache_max_gb]    15
    Should Not Be True    ${config}[expose_podman_socket]
    Should Not Be True    ${config}[service_active]
    Should Be Equal As Integers    ${config}[cache_size_mb]    0

    ${mode}  ${rc} =    Module state    stat -c %a ephemeral.env
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal    ${mode}    600
    ${mode}  ${rc} =    Module state    stat -c %a passwords.env
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal    ${mode}    600

    Put File    ${CURDIR}/mock_github.py    ${MOCK_SCRIPT}
    Execute Command    systemd-run --unit=github-ci-mock python3 ${MOCK_SCRIPT} serve ${MOCK_PORT} ${MOCK_STATE} ${GOOD_PAT} ${INSTALL_TOKEN} ${ENCODED_JIT}
    Wait Until Keyword Succeeds    30x    1s    Mock GitHub is healthy

Check runner app image runs rootless with keep-id mapping
    ${image}  ${rc} =    Execute Command    runagent -m ${module_id} printenv GITHUB_RUNNER_APP_IMAGE
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${image}
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} podman run --rm --entrypoint /bin/bash --userns=keep-id:uid=1000,gid=1000 --user=1000 ${image} -c 'id -u; docker --version; ./config.sh --version'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    Should Contain    ${output}    1000
    Should Contain    ${output}    Docker version
    Set Suite Variable    ${runner_image}    ${image}

Check configuration validation
    ${missing_pat} =    Evaluate    shlex.quote(json.dumps({"github_url": "https://github.com/owner/repo", "auth_mode": "pat"}))    modules=json,shlex
    ${output} =    Action fails    configure-module    ${missing_pat}
    Should Contain    ${output}    github_pat_required

    ${invalid_url} =    Evaluate    shlex.quote(json.dumps({"github_url": "http://example.org/owner/repo", "auth_mode": "pat", "github_pat": "x"}))    modules=json,shlex
    ${output} =    Action fails    configure-module    ${invalid_url}
    Should Contain    ${output}    invalid_github_url

    ${missing_app} =    Evaluate    shlex.quote(json.dumps({"github_url": "https://github.com/my-org", "auth_mode": "app"}))    modules=json,shlex
    ${output} =    Action fails    configure-module    ${missing_app}
    Should Contain    ${output}    github_app_id_required

    ${bad_memory} =    Evaluate    shlex.quote(json.dumps({"github_url": "https://github.com/owner/repo", "auth_mode": "pat", "github_pat": "x", "job_memory_limit": "0"}))    modules=json,shlex
    ${output} =    Action fails    configure-module    ${bad_memory}
    Should Contain    ${output}    invalid_memory_limit

Check PAT configuration, secret isolation and error reporting
    ${payload} =    Evaluate    shlex.quote(json.dumps({"github_url": "${MOCK_URL}/owner/repo", "auth_mode": "pat", "github_pat": "bad-pat", "runner_labels": "self-hosted,linux,x64,ns8", "expose_podman_socket": False, "job_cpu_limit": "2", "job_memory_limit": "4g", "shm_size_mb": 512, "cache_max_gb": 15}))    modules=json,shlex
    Configure    ${payload}

    ${config} =    Get config
    Should Be True    ${config}[configured]
    Should Be True    ${config}[has_pat]
    Should Not Be True    ${config}[has_private_key]
    Should Be Equal    ${config}[github_url]    ${MOCK_URL}/owner/repo
    Should Be Equal    ${config}[scope]    repository
    Should Be Equal    ${config}[auth_mode]    pat
    Should Be Equal    ${config}[runner_labels]    ${DEFAULT_LABELS}

    ${mode}  ${rc} =    Module state    stat -c %a passwords.env
    Should Be Equal    ${mode}    600
    ${mode}  ${rc} =    Module state    stat -c %a ephemeral.env
    Should Be Equal    ${mode}    600

    ${rc} =    Execute Command    runagent -m ${module_id} grep -q bad-pat environment
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}  0    PAT leaked into state/environment
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} python3 -c 'import agent,os; r=agent.redis_connect(use_replica=True); env=r.hgetall("module/"+os.environ["MODULE_ID"]+"/environment"); print(any("bad-pat" in str(v) for v in env.values()))'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    Should Be Equal    ${output}    False

    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} systemctl --user is-enabled github-runner.service
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    Should Be Equal    ${output}    enabled

    Wait Until Keyword Succeeds    30x    1s    Last error is authentication failure
    ${output}  ${rc} =    Stop runner service
    Should Be Equal As Integers    ${rc}  0    ${output}

Check reconfiguration preserves the saved PAT
    ${payload} =    Evaluate    shlex.quote(json.dumps({"github_url": "${MOCK_URL}/my-org", "auth_mode": "pat", "github_pat": "", "runner_labels": "self-hosted,linux,ns8,large", "expose_podman_socket": True, "job_cpu_limit": "", "job_memory_limit": "", "shm_size_mb": 1024, "cache_max_gb": 0}))    modules=json,shlex
    Configure    ${payload}

    ${config} =    Get config
    Should Be True    ${config}[has_pat]
    Should Be Equal    ${config}[github_url]    ${MOCK_URL}/my-org
    Should Be Equal    ${config}[scope]    organization
    Should Be Equal    ${config}[runner_labels]    self-hosted,linux,ns8,large
    Should Be True    ${config}[expose_podman_socket]
    Should Be Equal    ${config}[job_memory_limit]    ${EMPTY}
    Should Be Equal    ${config}[job_cpu_limit]    ${EMPTY}
    Should Be Equal As Integers    ${config}[shm_size_mb]    1024
    Should Be Equal As Integers    ${config}[cache_max_gb]    0
    ${rc} =    Execute Command    runagent -m ${module_id} grep -q bad-pat passwords.env
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0    Saved PAT was lost
    ${output}  ${rc} =    Stop runner service
    Should Be Equal As Integers    ${rc}  0    ${output}

Check GitHub App configuration and App JIT flow against mock API
    ${key} =    OperatingSystem.Get File    ${APP_KEY_FILE}
    ${payload} =    Evaluate    shlex.quote(json.dumps({"github_url": "${MOCK_URL}/my-org", "auth_mode": "app", "github_app_id": "123456", "github_app_installation_id": "789012", "github_app_private_key": $key, "runner_labels": "self-hosted,linux,ns8", "expose_podman_socket": False, "job_cpu_limit": "2", "job_memory_limit": "4g", "shm_size_mb": 512, "cache_max_gb": 15}))    modules=json,shlex
    Configure    ${payload}

    ${config} =    Get config
    Should Be True    ${config}[configured]
    Should Be True    ${config}[has_private_key]
    Should Not Be True    ${config}[has_pat]
    Should Be Equal    ${config}[auth_mode]    app
    Should Be Equal    ${config}[github_app_id]    123456
    Should Be Equal    ${config}[github_app_installation_id]    789012
    Should Not Contain    ${config}[github_url]    PRIVATE KEY
    ${mode}  ${rc} =    Module state    stat -c %a passwords.env
    Should Be Equal    ${mode}    600
    ${rc} =    Execute Command    runagent -m ${module_id} grep -q "PRIVATE KEY" environment
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}  0    private key leaked into environment
    ${output}  ${rc} =    Stop runner service
    Should Be Equal As Integers    ${rc}  0    ${output}

    Fetch JIT manually
    ${eph}  ${rc} =    Module state    cat ephemeral.env
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal    ${eph}    ENCODED_JIT_CONFIG=${ENCODED_JIT}
    ${mode}  ${rc} =    Module state    stat -c %a ephemeral.env
    Should Be Equal    ${mode}    600

    ${state} =    Mock state
    ${access} =    Evaluate    [r for r in $state["requests"] if r["path"].endswith("/access_tokens")]    modules=json
    Should Not Be Empty    ${access}
    ${ok} =    Evaluate    any(r["authorization"] == "Bearer ${INSTALL_TOKEN}" and r["path"].endswith("/orgs/my-org/actions/runners/generate-jitconfig") and r["payload"]["runner_group_id"] == 1 for r in $state["requests"])    modules=json
    Should Be True    ${ok}    No App installation-token JIT request recorded

Check PAT JIT flow records the repository payload and token
    ${payload} =    Evaluate    shlex.quote(json.dumps({"github_url": "${MOCK_URL}/owner/repo", "auth_mode": "pat", "github_pat": "good-pat", "runner_labels": "self-hosted,linux,x64,ns8", "expose_podman_socket": False, "job_cpu_limit": "2", "job_memory_limit": "4g", "shm_size_mb": 512, "cache_max_gb": 15}))    modules=json,shlex
    Configure    ${payload}
    ${output}  ${rc} =    Stop runner service
    Should Be Equal As Integers    ${rc}  0    ${output}

    Fetch JIT manually
    ${eph}  ${rc} =    Module state    cat ephemeral.env
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal    ${eph}    ENCODED_JIT_CONFIG=${ENCODED_JIT}

    ${state} =    Mock state
    ${ok} =    Evaluate    any(r["authorization"] == "Bearer good-pat" and r["path"].endswith("/repos/owner/repo/actions/runners/generate-jitconfig") and r["payload"]["labels"] == ["self-hosted", "linux", "x64", "ns8"] and r["payload"]["work_folder"] == "_work" for r in $state["requests"])    modules=json
    Should Be True    ${ok}    No repository PAT JIT request with the expected labels recorded
    ${config} =    Get config
    Should Be True    ${config}[has_pat]
    Should Not Be Equal    ${config}[last_token_at]    ${EMPTY}
    Should Contain    ${config}[last_runner_name]    github-runner1

Check cache usage and clear-cache action
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'podman volume exists runner-cache || podman volume create runner-cache'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'podman volume exists runner-buildcache || podman volume create runner-buildcache'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'podman run --rm --userns=keep-id:uid=1000,gid=1000 --user=1000 --volume=runner-cache:/data:Z --entrypoint /bin/sh ${runner_image} -c "dd if=/dev/zero of=/data/blob bs=1M count=2" >/dev/null 2>&1'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

    ${config} =    Get config
    Should Be True    ${config}[tool_cache_mb] >= 1
    Should Be True    ${config}[cache_size_mb] >= 1
    ${before_cache} =    Set Variable    ${config}[cache_size_mb]

    ${result} =    Run action    clear-cache
    Should Contain    ${result}[cleared_volumes]    runner-cache
    Should Contain    ${result}[cleared_volumes]    runner-buildcache
    Should Be True    ${result}[pruned_images]
    Should Be Empty    ${result}[errors]

    ${config} =    Get config
    Should Be True    ${config}[cache_size_mb] < ${before_cache}
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'test ! -e "$(podman volume inspect -f "{{.Mountpoint}}" runner-cache)/blob"'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check clone and restore hooks recreate 0600 ephemeral.env
    ${rc} =    Execute Command    runagent -m ${module_id} rm -f ephemeral.env
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${rc} =    Execute Command    runagent -m ${module_id} chmod 644 passwords.env
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'echo "{}" | python3 "$AGENT_INSTALL_DIR/actions/clone-module/50prepare_state"'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${mode}  ${rc} =    Module state    stat -c %a ephemeral.env
    Should Be Equal    ${mode}    600
    ${mode}  ${rc} =    Module state    stat -c %a passwords.env
    Should Be Equal    ${mode}    600

    ${rc} =    Execute Command    runagent -m ${module_id} rm -f ephemeral.env
    ...    return_rc=True  return_stdout=False
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'echo "{}" | python3 "$AGENT_INSTALL_DIR/actions/restore-module/50prepare_state"'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${mode}  ${rc} =    Module state    stat -c %a ephemeral.env
    Should Be Equal    ${mode}    600

Check if github-runner is removed correctly
    ${rc} =    Execute Command    remove-module --no-preserve ${module_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    Execute Command    systemctl stop github-ci-mock
