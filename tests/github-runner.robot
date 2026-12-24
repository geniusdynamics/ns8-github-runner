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
# A release from before job slots, to test the upgrade from it
${PREVIOUS_IMAGE}   ghcr.io/geniusdynamics/github-runner:1.1.0-testing.2
${CALLBACK_URL}     https://node.example.org/cluster-admin/apps/github-runner1/github-app-callback.html

*** Keywords ***
Run action
    [Arguments]    ${action}    ${data}={}
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/${action} --data '${data}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${action} failed: ${output}
    # Some actions have no output
    ${result} =    Evaluate    json.loads($output.strip() or 'null')    modules=json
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
    Run Keyword And Ignore Error    Execute Command    rm -f ${MOCK_STATE} ${MOCK_SCRIPT} /root/APP_KEY

Runner status is
    [Arguments]    ${phase}
    ${status} =    Run action    get-runner-status
    Should Be Equal    ${status}[phase]    ${phase}    ${status}
    RETURN    ${status}

Slot has run a job
    [Arguments]    ${slot}
    ${status} =    Run action    get-runner-status
    ${found} =    Evaluate    any(j["slot"] == ${slot} for j in $status["recent_jobs"])
    Should Be True    ${found}    ${status}
    RETURN    ${status}

Unit state is
    [Arguments]    ${verb}    ${unit}    ${expected}
    # is-active and is-enabled exit with an error for inactive and disabled
    ${output} =    Execute Command    runagent -m ${module_id} systemctl --user ${verb} ${unit}
    Should Be Equal    ${output}    ${expected}

Registered runners
    ${output}  ${rc} =    Execute Command    curl -fsS -H 'Authorization: Bearer ${INSTALL_TOKEN}' ${MOCK_URL}/api/v3/orgs/my-org/actions/runners
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    RETURN    ${output}

Runner has completed jobs
    [Arguments]    ${count}
    ${status} =    Run action    get-runner-status
    Should Be True    ${status}[jobs_total] >= ${count}    ${status}
    RETURN    ${status}

Unit is active
    [Arguments]    ${instance}    ${unit}
    ${output}  ${rc} =    Execute Command    runagent -m ${instance} systemctl --user is-active ${unit}
    ...    return_rc=True
    Should Be Equal    ${output}    active    ${unit}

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
    Should Be Equal As Integers    ${config}[runner_slots]    1
    Should Be True    ${config}[dependency_cache]
    Should Be Equal As Integers    ${config}[dep_cache_max_gb]    30
    Should Be Equal    ${config}[extra_packages]    ${EMPTY}
    Should Be Equal As Integers    ${config}[dep_cache_mb]    0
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
    Put File    ${APP_KEY_FILE}    /root/APP_KEY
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

Check the job workspace is writable with the cache volumes mounted
    # Podman creates a missing parent of a mount point owned by root: the runner
    # then comes online and fails every job
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} podman run --rm --entrypoint /bin/bash --userns=keep-id:uid=1000,gid=1000 --user=1000 --volume=runner-cache:/home/runner/_work/_tool:z ${runner_image} -c 'mkdir /home/runner/_work/_temp && touch /home/runner/_work/_tool/probe && rm /home/runner/_work/_tool/probe && sudo -n id -u'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    Should Be Equal    ${output}    0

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

    FOR    ${name}    IN    foo;id    -o    sudo-    a/b    pkg=1.0    x:arm64
        ${bad_package} =    Evaluate    shlex.quote(json.dumps({"github_url": "https://github.com/owner/repo", "auth_mode": "pat", "github_pat": "x", "extra_packages": $name}))    modules=json,shlex
        ${output} =    Action fails    configure-module    ${bad_package}
        Should Contain    ${output}    invalid_extra_packages
    END

    # Out of the range of the input schema
    ${bad_slots} =    Evaluate    shlex.quote(json.dumps({"github_url": "https://github.com/owner/repo", "auth_mode": "pat", "github_pat": "x", "runner_slots": 9}))    modules=json,shlex
    ${output} =    Action fails    configure-module    ${bad_slots}
    Should Contain    ${output}    runner_slots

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
    Should Not Be True    ${result}[job_running]
    Should Be Equal    ${result}[caches][tool]    cleared
    Should Be Equal    ${result}[caches][build]    cleared
    Should Be True    $result["caches"]["dependency"] in ("cleared", "empty")

    ${config} =    Get config
    Should Be True    ${config}[cache_size_mb] < ${before_cache}
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'test ! -e "$(podman volume inspect -f "{{.Mountpoint}}" runner-cache)/blob"'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check the runner runs jobs one after the other
    # The real app image with a scripted run.sh: everything but GitHub is real,
    # including the resource limits, the volumes and the systemd unit
    Put File    ${CURDIR}/fixtures/fake-run.sh    /tmp/fake-run/run.sh    mode=0755
    ${output}  ${rc} =    Execute Command    printf 'FROM ${runner_image}\\nCOPY --chmod=0755 run.sh /home/runner/run.sh\\n' > /tmp/fake-run/Containerfile && chmod -R a+rX /tmp/fake-run && runagent -m ${module_id} podman build -q -t localhost/fake-runner:ci /tmp/fake-run
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    ${rc} =    Execute Command    runagent -m ${module_id} python3 -c 'import agent; agent.set_env("GITHUB_RUNNER_APP_IMAGE", "localhost/fake-runner:ci")'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    Run action    restart-runner
    # The first job also builds images and downloads the Android tools
    ${status} =    Wait Until Keyword Succeeds    150x    2s    Runner has completed jobs    2
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} podman run --rm --user=1000 --userns=keep-id:uid=1000,gid=1000 --volume=runner-cache:/data:z --entrypoint cat ${runner_image} /data/build.log /data/job-env.log /data/store-check.log
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    Should Contain    ${output}    BUILD-OK    ${output}
    # The job network, runtime directory and build cache over two jobs
    Should Contain    ${output}    XDG-OK    ${output}
    Should Contain    ${output}    TMPDIR-OK    ${output}
    Should Contain    ${output}    MTU-OK    ${output}
    Should Contain    ${output}    MTU-PROBING-OK    ${output}
    Should Contain    ${output}    STORE-OK    ${output}
    Should Be Equal    ${status}[recent_jobs][0][name]    ci probe
    Should Be Equal    ${status}[recent_jobs][0][result]    Succeeded
    Should Be Equal As Integers    ${status}[jobs_failed]    0
    Should Be Equal    ${status}[last_error]    ${EMPTY}
    Should Be True    ${status}[service_active]
    Log    Limits not applied on this node: ${status}[warnings]

Check reading the status does not disturb a running job
    # A private SELinux label on the cache volumes would lock the job out
    Wait Until Keyword Succeeds    60x    1s    Runner status is    busy
    Get config
    ${output}  ${rc} =    Module state    podman exec github-runner touch /home/runner/_work/_tool/still-writable
    Should Be Equal As Integers    ${rc}  0    ${output}

Check the cache is not cleared while a job runs
    Wait Until Keyword Succeeds    60x    1s    Runner status is    busy
    ${result} =    Run action    clear-cache
    Should Be True    ${result}[job_running]    ${result}
    Should Be Empty    ${result}[cleared_volumes]
    Should Not Be True    ${result}[pruned_images]
    Should Be Equal    ${result}[caches][tool]    skipped
    Should Not Be Empty    ${result}[errors]
    ${output}  ${rc} =    Module state    sh -c 'm="$(podman volume inspect -f "{{.Mountpoint}}" runner-cache)"; echo "$m"; ls -ld "$m" "$m"/* 2>&1'
    Log    Volume seen from the node: ${output}
    # Look from a container, as the jobs do
    ${output}  ${rc} =    Module state    podman run --rm --userns=keep-id:uid=1000,gid=1000 --user=1000 --volume=runner-cache:/data:z --entrypoint /bin/sh ${runner_image} -c 'ls -la /data; test -e /data/still-writable'
    Should Be Equal As Integers    ${rc}  0    The cache of a running job was cleared: ${output}

Check two slots run jobs at the same time
    # The other settings and the saved PAT are kept
    Configure    '{"github_url":"${MOCK_URL}/owner/repo","auth_mode":"pat","runner_slots":2}'
    ${config} =    Get config
    Should Be Equal As Integers    ${config}[runner_slots]    2
    Should Be True    ${config}[has_pat]
    Should Be Equal    ${config}[runner_labels]    ${DEFAULT_LABELS}
    Unit state is    is-enabled    github-runner.service    enabled
    Unit state is    is-enabled    github-runner@2.service    enabled
    Unit state is    is-enabled    github-runner@3.service    disabled
    # The first job of the new slot builds images in its own empty tool cache
    ${status} =    Wait Until Keyword Succeeds    150x    2s    Slot has run a job    2
    Should Be Equal As Integers    ${status}[runner_slots]    2
    Length Should Be    ${status}[slots]    2
    Should Be Equal As Integers    ${status}[slots][1][slot]    2
    Should Be True    ${status}[slots][0][service_active]
    Should Be True    ${status}[slots][1][service_active]
    Should Contain    ${status}[slots][1][runner_name]    -s2-
    ${mode}  ${rc} =    Module state    stat -c %a ephemeral-2.env
    Should Be Equal    ${mode}    600
    ${rc} =    Execute Command    runagent -m ${module_id} sh -c 'podman volume exists runner-cache-2 && podman volume exists runner-buildcache-2 && podman volume exists runner-depcache'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${output}  ${rc} =    Module state    sh -c 'grep -v "^#" "$AGENT_INSTALL_DIR/etc/state-include.conf"'
    Should Be Equal    ${output}    state/passwords.env

Check a removed slot stops and its cache can be cleared
    Configure    '{"github_url":"${MOCK_URL}/owner/repo","auth_mode":"pat","runner_slots":1}'
    Unit state is    is-enabled    github-runner@2.service    disabled
    Wait Until Keyword Succeeds    100x    1s    Unit state is    is-active    github-runner@2.service    inactive
    ${status} =    Run action    get-runner-status
    Length Should Be    ${status}[slots]    1
    ${output}  ${rc} =    Stop runner service
    Should Be Equal As Integers    ${rc}  0    ${output}
    ${result} =    Run action    clear-cache
    Should Be Empty    ${result}[errors]
    Should Not Be True    ${result}[job_running]
    Should Contain    ${result}[cleared_volumes]    runner-cache-2
    Should Contain    ${result}[cleared_volumes]    runner-depcache
    Should Be Equal    ${result}[caches]    ${{ {"tool": "cleared", "dependency": "cleared", "build": "cleared"} }}
    ${rc} =    Execute Command    runagent -m ${module_id} podman volume exists runner-cache-2
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  1    The volume of the removed slot is still there

Check a runner that cannot start is reported
    Execute Command    runagent -m ${module_id} python3 -c 'import agent; agent.set_env("GITHUB_RUNNER_APP_IMAGE", "localhost/missing:ci")'
    Run action    restart-runner
    ${status} =    Wait Until Keyword Succeeds    60x    2s    Runner status is    error
    Should Not Be Equal    ${status}[last_error]    ${EMPTY}
    Should Not Be Equal    ${status}[next_retry_at]    ${EMPTY}
    Should Be True    ${status}[service_active]
    Execute Command    runagent -m ${module_id} python3 -c 'import agent; agent.set_env("GITHUB_RUNNER_APP_IMAGE", "localhost/fake-runner:ci")'

Check the connection to GitHub is verified
    ${result} =    Run action    check-connection
    Should Be True    ${result}[ok]    ${result}
    Should Be Empty    ${result}[error]

Check a GitHub App is created and connected
    ${person} =    Evaluate    shlex.quote(json.dumps({"github_url": "${MOCK_URL}/a-person", "redirect_url": "${CALLBACK_URL}"}))    modules=json,shlex
    ${output} =    Action fails    prepare-github-app    ${person}
    Should Contain    ${output}    personal_account

    ${form} =    Run action    prepare-github-app    {"github_url":"${MOCK_URL}/my-org","redirect_url":"${CALLBACK_URL}"}
    ${manifest} =    Evaluate    json.loads($form["manifest"])    modules=json
    Should Be Equal    ${manifest}[default_permissions]    ${{ {"organization_self_hosted_runners": "write"} }}
    Should Be Equal    ${manifest}[redirect_url]    ${CALLBACK_URL}

    ${output} =    Action fails    complete-github-app    '{"code":"ci-code","state":"forged"}'
    Should Contain    ${output}    invalid_state

    ${links} =    Run action    complete-github-app    {"code":"ci-code","state":"${form}[state]"}
    Should Be Equal    ${links}[slug]    ns8-runner-ci
    ${config} =    Get config
    Should Be Equal    ${config}[auth_mode]    app
    Should Be Equal    ${config}[github_app_id]    654321
    Should Be Equal    ${config}[github_url]    ${MOCK_URL}/my-org
    Should Be True    ${config}[has_private_key]
    ${mode}  ${rc} =    Module state    stat -c %a passwords.env
    Should Be Equal    ${mode}    600
    ${rc} =    Execute Command    runagent -m ${module_id} grep -q "PRIVATE KEY" environment
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}  0    private key leaked into environment
    # The installation is looked up, and the runner connects by itself
    ${before} =    Run action    get-runner-status
    Wait Until Keyword Succeeds    60x    2s    Runner has completed jobs    ${before}[jobs_total] + 1

Check stopping removes the runner from GitHub
    # The mock does not remove a runner after its job, as GitHub does: look for
    # the one that is running a job when the service stops
    ${status} =    Wait Until Keyword Succeeds    60x    1s    Runner status is    busy
    ${listed} =    Registered runners
    Should Contain    ${listed}    ${status}[runner_name]
    ${output}  ${rc} =    Stop runner service
    Should Be Equal As Integers    ${rc}  0    ${output}
    Runner status is    stopped
    ${listed} =    Registered runners
    Should Not Contain    ${listed}    ${status}[runner_name]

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

Check an instance of the previous release upgrades without new settings
    ${output}  ${rc} =    Execute Command    add-module ${PREVIOUS_IMAGE} 1
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    ${data} =    Evaluate    ${output}
    ${old} =    Set Variable    ${data}[module_id]
    ${payload} =    Evaluate    shlex.quote(json.dumps({"github_url": "${MOCK_URL}/owner/repo", "auth_mode": "pat", "github_pat": "good-pat", "runner_labels": "self-hosted,linux,upgrade", "cache_max_gb": 7}))    modules=json,shlex
    ${output}  ${rc} =    Execute Command    api-cli run module/${old}/configure-module --data ${payload}
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}

    ${update} =    Evaluate    shlex.quote(json.dumps({"module_url": "${IMAGE_URL}", "instances": ["${old}"], "force": True}))    modules=json,shlex
    ${output}  ${rc} =    Execute Command    api-cli run update-module --data ${update}
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}

    ${output}  ${rc} =    Execute Command    api-cli run module/${old}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    ${config} =    Evaluate    json.loads($output)    modules=json
    Should Be Equal    ${config}[github_url]    ${MOCK_URL}/owner/repo
    Should Be Equal    ${config}[runner_labels]    self-hosted,linux,upgrade
    Should Be True    ${config}[has_pat]
    Should Be Equal As Integers    ${config}[cache_max_gb]    7
    Should Be Equal As Integers    ${config}[runner_slots]    1
    Should Be True    ${config}[dependency_cache]
    Should Be Equal As Integers    ${config}[dep_cache_max_gb]    30
    Should Be Equal    ${config}[extra_packages]    ${EMPTY}
    Should Be True    ${config}[service_active]
    ${image}  ${rc} =    Execute Command    runagent -m ${old} printenv GITHUB_RUNNER_APP_IMAGE
    ...    return_rc=True
    Should Be Equal    ${image}    ${runner_image}
    ${output}  ${rc} =    Execute Command    runagent -m ${old} systemctl --user is-enabled github-runner.service
    ...    return_rc=True
    Should Be Equal    ${output}    enabled

    # The upgraded instance takes more slots like a new one
    ${output}  ${rc} =    Execute Command    api-cli run module/${old}/configure-module --data '{"github_url":"${MOCK_URL}/owner/repo","auth_mode":"pat","runner_slots":2}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0    ${output}
    Wait Until Keyword Succeeds    30x    1s    Unit is active    ${old}    github-runner@2.service
    ${rc} =    Execute Command    remove-module --no-preserve ${old}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check if github-runner is removed correctly
    ${rc} =    Execute Command    remove-module --no-preserve ${module_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    Execute Command    systemctl stop github-ci-mock
