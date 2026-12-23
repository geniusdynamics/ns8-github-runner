<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("settings.title") }}</h2>
      </cv-column>
    </cv-row>

    <cv-row v-if="error.getConfiguration">
      <cv-column>
        <NsInlineNotification
          kind="error"
          :title="$t('action.get-configuration')"
          :description="error.getConfiguration"
          :showCloseButton="false"
        />
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column>
        <RunnerStatusTile
          ref="status"
          :githubUrl="saved_github_url"
          @update="onRunnerStatus"
        />
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column>
        <NsInlineNotification
          kind="warning"
          :title="$t('settings.security_title')"
          :description="$t('settings.security_description')"
          :showCloseButton="false"
        />
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column>
        <cv-tile :light="true">
          <cv-form novalidate @submit.prevent="configureModule">
            <NsTextInput
              :label="$t('settings.github_url')"
              placeholder="https://github.com/owner/repo"
              v-model.trim="github_url"
              :helper-text="$t('settings.github_url_helper')"
              :invalid-message="error.github_url"
              :disabled="isFormDisabled"
              ref="github_url"
            />
            <p v-if="target" class="field-link">
              <a
                :href="runnersLink"
                class="bx--link"
                target="_blank"
                rel="noopener noreferrer"
                >{{ $t("settings.open_runners_page") }}</a
              >
            </p>

            <div class="radio-group-wrapper mg-bottom-md">
              <label class="bx--label">{{ $t("settings.auth_mode") }}</label>
              <cv-radio-group :vertical="true">
                <cv-radio-button
                  v-model="auth_mode"
                  name="auth_mode"
                  value="app"
                  :label="$t('settings.auth_mode_app')"
                  :disabled="isFormDisabled"
                />
                <cv-radio-button
                  v-model="auth_mode"
                  name="auth_mode"
                  value="pat"
                  :label="$t('settings.auth_mode_pat')"
                  :disabled="isFormDisabled"
                />
              </cv-radio-group>
              <p v-if="error.auth_mode" class="invalid-text">
                {{ error.auth_mode }}
              </p>
            </div>

            <template v-if="auth_mode === 'pat'">
              <p class="mg-bottom-sm">{{ patSteps }}</p>
              <p class="field-link mg-bottom-md">
                <a
                  v-if="target"
                  :href="newTokenLink"
                  class="bx--link"
                  target="_blank"
                  rel="noopener noreferrer"
                  >{{ $t("settings.create_token") }}</a
                >
                <span v-else>{{ $t("settings.enter_url_first") }}</span>
              </p>
              <NsTextInput
                :label="$t('settings.github_pat')"
                type="password"
                placeholder="github_pat_..."
                v-model.trim="github_pat"
                :helper-text="githubPatHelper"
                :invalid-message="error.github_pat"
                :disabled="isFormDisabled"
                ref="github_pat"
              />
            </template>

            <template v-else>
              <GithubAppSetup
                :githubUrl="github_url"
                :savedUrl="saved_github_url"
                :appId="saved_app_id"
                :hasPrivateKey="has_private_key"
                :slug="github_app_slug"
                :installUrl="github_app_install_url"
                :settingsUrl="github_app_settings_url"
                :phase="runnerPhase"
                :disabled="isFormDisabled"
                @created="onAppCreated"
              />
              <cv-accordion class="maxwidth mg-bottom-lg">
                <cv-accordion-item :open="manualAppOpen">
                  <template slot="title">{{
                    $t("settings.existing_app")
                  }}</template>
                  <template slot="content">
                    <p class="mg-bottom-md">
                      {{
                        target && target.scope === "organization"
                          ? $t("settings.app_permission_organization")
                          : $t("settings.app_permission_repository")
                      }}
                    </p>
                    <NsTextInput
                      :label="$t('settings.github_app_id')"
                      placeholder="123456"
                      v-model.trim="github_app_id"
                      :invalid-message="error.github_app_id"
                      :disabled="isFormDisabled"
                      ref="github_app_id"
                    />
                    <div class="bx--form-item mg-bottom-md">
                      <cv-text-area
                        :label="$t('settings.github_app_private_key')"
                        v-model.trim="github_app_private_key"
                        :placeholder="
                          has_private_key
                            ? $t('settings.private_key_saved_placeholder')
                            : '-----BEGIN RSA PRIVATE KEY-----'
                        "
                        :helper-text="privateKeyHelper"
                        :disabled="isFormDisabled"
                        :rows="6"
                        class="monospace-textarea"
                        ref="github_app_private_key"
                      />
                      <p
                        v-if="error.github_app_private_key"
                        class="invalid-text"
                      >
                        {{ error.github_app_private_key }}
                      </p>
                      <p v-if="github_app_settings_url" class="field-link">
                        <a
                          :href="github_app_settings_url + '#private-key'"
                          class="bx--link"
                          target="_blank"
                          rel="noopener noreferrer"
                          >{{ $t("settings.new_private_key") }}</a
                        >
                      </p>
                    </div>
                    <NsTextInput
                      :label="$t('settings.github_app_installation_id')"
                      :placeholder="$t('settings.automatic')"
                      v-model.trim="github_app_installation_id"
                      :helper-text="
                        $t('settings.github_app_installation_id_helper')
                      "
                      :invalid-message="error.github_app_installation_id"
                      :disabled="isFormDisabled"
                      ref="github_app_installation_id"
                    />
                  </template>
                </cv-accordion-item>
              </cv-accordion>
            </template>

            <NsTextInput
              :label="$t('settings.runner_labels')"
              placeholder="self-hosted,linux,x64,ns8"
              v-model.trim="runner_labels"
              :helper-text="$t('settings.runner_labels_helper')"
              :invalid-message="error.runner_labels"
              :disabled="isFormDisabled"
              ref="runner_labels"
            />

            <NsTextInput
              :label="$t('settings.runner_name')"
              :placeholder="$t('settings.runner_name_placeholder')"
              v-model.trim="runner_name"
              :helper-text="$t('settings.runner_name_helper')"
              :invalid-message="error.runner_name"
              :disabled="isFormDisabled"
              ref="runner_name"
            />

            <NsTextInput
              :label="$t('settings.runner_slots')"
              type="number"
              min="1"
              max="8"
              placeholder="1"
              v-model.trim="runner_slots"
              :helper-text="$t('settings.runner_slots_helper')"
              :invalid-message="error.runner_slots"
              :disabled="isFormDisabled"
              ref="runner_slots"
            />

            <cv-accordion ref="accordion" class="maxwidth mg-bottom-lg">
              <cv-accordion-item :open="advancedOpen">
                <template slot="title">{{ $t("settings.advanced") }}</template>
                <template slot="content">
                  <NsTextInput
                    :label="$t('settings.runner_group_id')"
                    type="number"
                    placeholder="1"
                    v-model.trim="runner_group_id"
                    :helper-text="$t('settings.runner_group_id_helper')"
                    :invalid-message="error.runner_group_id"
                    :disabled="isFormDisabled"
                    ref="runner_group_id"
                  />
                  <NsTextInput
                    :label="$t('settings.job_cpu_limit')"
                    placeholder="2"
                    v-model.trim="job_cpu_limit"
                    :helper-text="$t('settings.job_cpu_limit_helper')"
                    :invalid-message="error.job_cpu_limit"
                    :disabled="isFormDisabled"
                    ref="job_cpu_limit"
                  />
                  <NsTextInput
                    :label="$t('settings.job_memory_limit')"
                    placeholder="4g"
                    v-model.trim="job_memory_limit"
                    :helper-text="$t('settings.job_memory_limit_helper')"
                    :invalid-message="error.job_memory_limit"
                    :disabled="isFormDisabled"
                    ref="job_memory_limit"
                  />
                  <NsTextInput
                    :label="$t('settings.shm_size_mb')"
                    type="number"
                    placeholder="512"
                    v-model.trim="shm_size_mb"
                    :helper-text="$t('settings.shm_size_mb_helper')"
                    :invalid-message="error.shm_size_mb"
                    :disabled="isFormDisabled"
                    ref="shm_size_mb"
                  />
                  <NsTextInput
                    :label="$t('settings.cache_max_gb')"
                    type="number"
                    placeholder="15"
                    v-model.trim="cache_max_gb"
                    :helper-text="$t('settings.cache_max_gb_helper')"
                    :invalid-message="error.cache_max_gb"
                    :disabled="isFormDisabled"
                    ref="cache_max_gb"
                  />
                  <NsToggle
                    :label="$t('settings.dependency_cache')"
                    value="dependency_cache"
                    :form-item="true"
                    v-model="dependency_cache"
                    :disabled="isFormDisabled"
                    ref="dependency_cache"
                  >
                    <template slot="text-left">{{
                      $t("common.disabled")
                    }}</template>
                    <template slot="text-right">{{
                      $t("common.enabled")
                    }}</template>
                  </NsToggle>
                  <p class="toggle-helper bx--form__helper-text">
                    {{ $t("settings.dependency_cache_helper") }}
                  </p>
                  <NsTextInput
                    :label="$t('settings.dep_cache_max_gb')"
                    type="number"
                    placeholder="30"
                    v-model.trim="dep_cache_max_gb"
                    :helper-text="$t('settings.dep_cache_max_gb_helper')"
                    :invalid-message="error.dep_cache_max_gb"
                    :disabled="isFormDisabled"
                    ref="dep_cache_max_gb"
                  />
                  <NsTextInput
                    :label="$t('settings.extra_packages')"
                    placeholder="libpq-dev, ffmpeg"
                    v-model.trim="extra_packages"
                    :helper-text="$t('settings.extra_packages_helper')"
                    :invalid-message="error.extra_packages"
                    :disabled="isFormDisabled"
                    ref="extra_packages"
                  />
                  <NsToggle
                    :label="$t('settings.expose_podman_socket')"
                    value="expose_podman_socket"
                    :form-item="true"
                    v-model="expose_podman_socket"
                    :disabled="isFormDisabled"
                    ref="expose_podman_socket"
                  >
                    <template slot="text-left">{{
                      $t("common.disabled")
                    }}</template>
                    <template slot="text-right">{{
                      $t("common.enabled")
                    }}</template>
                  </NsToggle>
                  <NsInlineNotification
                    v-if="expose_podman_socket"
                    kind="warning"
                    :title="$t('settings.podman_socket_warning_title')"
                    :description="
                      $t('settings.podman_socket_warning_description')
                    "
                    :showCloseButton="false"
                  />
                </template>
              </cv-accordion-item>
            </cv-accordion>

            <cv-row v-if="error.configureModule">
              <cv-column>
                <NsInlineNotification
                  kind="error"
                  :title="$t('action.configure-module')"
                  :description="error.configureModule"
                  :showCloseButton="false"
                />
              </cv-column>
            </cv-row>
            <cv-row v-if="validationErrorDetails.length">
              <cv-column>
                <NsInlineNotification
                  kind="error"
                  :title="$t('settings.validation_error_title')"
                  :showCloseButton="false"
                >
                  <template #description>
                    <div
                      v-for="(detail, index) in validationErrorDetails"
                      :key="index"
                    >
                      {{ detail }}
                    </div>
                  </template>
                </NsInlineNotification>
              </cv-column>
            </cv-row>

            <NsButton
              kind="primary"
              :icon="Save20"
              :loading="loading.configureModule"
              :disabled="isFormDisabled"
              >{{ $t("settings.save") }}</NsButton
            >
            <NsButton
              v-if="configured"
              kind="ghost"
              type="button"
              :loading="loading.checkConnection"
              :disabled="isFormDisabled || loading.checkConnection"
              @click="checkConnection"
              >{{ $t("settings.check_connection") }}</NsButton
            >
            <div class="mg-top-md">
              <NsInlineNotification
                v-if="error.checkConnection"
                kind="error"
                :title="$t('settings.check_connection_failed')"
                :description="error.checkConnection"
                :showCloseButton="false"
              />
              <template v-else-if="connection">
                <NsInlineNotification
                  kind="success"
                  :title="$t('settings.check_connection_ok')"
                  :description="
                    $t('settings.check_connection_runners', {
                      online: connection.online_runners,
                      total: connection.total_runners,
                    })
                  "
                  :showCloseButton="false"
                />
                <NsInlineNotification
                  v-for="warning in connection.warnings"
                  :key="warning"
                  kind="warning"
                  :title="$t('connection_warning.' + warning)"
                  :description="
                    $t('connection_warning.' + warning + '_description')
                  "
                  :showCloseButton="false"
                />
              </template>
            </div>
          </cv-form>
        </cv-tile>
      </cv-column>
    </cv-row>

    <!-- Cache management -->
    <cv-row>
      <cv-column>
        <cv-tile :light="true">
          <h4 class="mg-bottom-sm">{{ $t("settings.cache_management") }}</h4>
          <p class="mg-bottom-md">
            {{ $t("settings.cache_description") }}
          </p>
          <p class="mg-bottom-md">
            <strong>{{ $t("settings.current_cache_usage") }}:</strong>
            {{ formatSize(cache_size_mb) }}
            ({{ $t("settings.tool_cache") }}: {{ formatSize(tool_cache_mb) }},
            {{ $t("settings.dep_cache") }}: {{ formatSize(dep_cache_mb) }},
            {{ $t("settings.build_cache") }}: {{ formatSize(build_cache_mb) }})
          </p>
          <NsInlineNotification
            v-if="clearCacheRefused"
            kind="warning"
            :title="$t('settings.cache_not_cleared_title')"
            :description="$t('settings.cache_not_cleared_description')"
            :showCloseButton="false"
          />
          <NsInlineNotification
            v-if="error.clearCache && !clearCacheModalVisible"
            kind="error"
            :title="$t('action.clear-cache')"
            :description="error.clearCache"
            :showCloseButton="false"
          />
          <NsButton
            kind="danger--tertiary"
            :icon="TrashCan20"
            :loading="loading.clearCache"
            :disabled="
              isFormDisabled || loading.clearCache || cache_size_mb === 0
            "
            @click="askClearCache"
            >{{ $t("settings.clear_cache") }}</NsButton
          >
        </cv-tile>
      </cv-column>
    </cv-row>

    <NsModal
      kind="danger"
      size="default"
      :visible="clearCacheModalVisible"
      :primary-button-disabled="loading.clearCache"
      :isLoading="loading.clearCache"
      @modal-hidden="clearCacheModalVisible = false"
      @primary-click="clearCache"
    >
      <template slot="title">{{ $t("settings.clear_cache") }}</template>
      <template slot="content">
        <NsInlineNotification
          kind="warning"
          :title="$t('settings.clear_cache_warning_title')"
          :description="$t('settings.clear_cache_warning_description')"
          :showCloseButton="false"
        />
        <NsInlineNotification
          v-if="error.clearCache"
          kind="error"
          :title="$t('action.clear-cache')"
          :description="error.clearCache"
          :showCloseButton="false"
        />
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{
        $t("settings.clear_cache_confirm")
      }}</template>
    </NsModal>
  </cv-grid>
</template>

<script>
import to from "await-to-js";
import { mapState } from "vuex";
import {
  QueryParamService,
  UtilService,
  TaskService,
  IconService,
  PageTitleService,
} from "@nethserver/ns8-ui-lib";
import runnerTasks from "../mixins/runnerTasks";
import RunnerStatusTile from "../components/RunnerStatusTile";
import GithubAppSetup from "../components/GithubAppSetup";
import { newTokenUrl, parseTarget, runnersUrl } from "../lib/github";

// Exact Debian package names, as the configure-module action accepts them
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{0,62}[a-z0-9+]$/;
const MAX_PACKAGES = 50;
const MAX_PACKAGES_LENGTH = 2000;

const ADVANCED_FIELDS = [
  "runner_group_id",
  "job_cpu_limit",
  "job_memory_limit",
  "shm_size_mb",
  "cache_max_gb",
  "dep_cache_max_gb",
  "extra_packages",
];

export default {
  name: "Settings",
  components: { RunnerStatusTile, GithubAppSetup },
  mixins: [
    runnerTasks,
    TaskService,
    IconService,
    UtilService,
    QueryParamService,
    PageTitleService,
  ],
  pageTitle() {
    return this.$t("settings.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "settings" },
      urlCheckInterval: null,
      github_url: "",
      saved_github_url: "",
      auth_mode: "app",
      github_pat: "",
      has_pat: false,
      github_app_id: "",
      saved_app_id: "",
      github_app_installation_id: "",
      github_app_private_key: "",
      has_private_key: false,
      github_app_slug: "",
      github_app_install_url: "",
      github_app_settings_url: "",
      runner_name: "",
      runner_labels: "self-hosted,linux,x64,ns8",
      runner_slots: 1,
      runner_group_id: 1,
      expose_podman_socket: false,
      job_memory_limit: "4g",
      job_cpu_limit: "2",
      shm_size_mb: 512,
      cache_max_gb: 15,
      dependency_cache: true,
      dep_cache_max_gb: 30,
      extra_packages: "",
      tool_cache_mb: 0,
      dep_cache_mb: 0,
      build_cache_mb: 0,
      cache_size_mb: 0,
      configured: false,
      runnerPhase: "",
      connection: null,
      advancedOpen: false,
      manualAppOpen: false,
      clearCacheModalVisible: false,
      // The backend cleared nothing because a job is running
      clearCacheRefused: false,
      validationErrorDetails: [],
      loading: {
        getConfiguration: false,
        configureModule: false,
        clearCache: false,
        checkConnection: false,
      },
      error: {
        getConfiguration: "",
        configureModule: "",
        clearCache: "",
        checkConnection: "",
        github_url: "",
        auth_mode: "",
        github_pat: "",
        github_app_id: "",
        github_app_installation_id: "",
        github_app_private_key: "",
        runner_name: "",
        runner_labels: "",
        runner_slots: "",
        runner_group_id: "",
        job_cpu_limit: "",
        job_memory_limit: "",
        shm_size_mb: "",
        cache_max_gb: "",
        dep_cache_max_gb: "",
        extra_packages: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    target() {
      return parseTarget(this.github_url);
    },
    runnersLink() {
      return runnersUrl(this.target);
    },
    newTokenLink() {
      return newTokenUrl(this.target, this.instanceName);
    },
    patSteps() {
      return this.target && this.target.scope === "organization"
        ? this.$t("settings.pat_steps_organization", {
            owner: this.target.owner,
          })
        : this.$t("settings.pat_steps_repository", {
            repo: (this.target && this.target.repo) || "-",
          });
    },
    isFormDisabled() {
      return (
        this.loading.getConfiguration ||
        this.loading.configureModule ||
        this.loading.clearCache
      );
    },
    githubPatHelper() {
      return this.has_pat ? this.$t("settings.secret_saved_helper") : "";
    },
    privateKeyHelper() {
      const base = this.$t("settings.github_app_private_key_helper");
      if (this.has_private_key) {
        return base + " " + this.$t("settings.secret_saved_helper");
      }
      return base;
    },
  },
  created() {
    this.getConfiguration();
  },
  beforeRouteEnter(to, from, next) {
    next((vm) => {
      vm.watchQueryData(vm);
      vm.urlCheckInterval = vm.initUrlBindingForApp(vm, vm.q.page);
    });
  },
  beforeRouteLeave(to, from, next) {
    clearInterval(this.urlCheckInterval);
    next();
  },
  methods: {
    async getConfiguration() {
      this.loading.getConfiguration = true;
      this.error.getConfiguration = "";
      const taskAction = "get-configuration";
      const eventId = this.getUuid();
      this.core.$root.$once(
        `${taskAction}-aborted-${eventId}`,
        this.getConfigurationAborted
      );
      this.core.$root.$once(
        `${taskAction}-completed-${eventId}`,
        this.getConfigurationCompleted
      );
      const res = await to(
        this.createModuleTaskForApp(this.instanceName, {
          action: taskAction,
          extra: {
            title: this.$t("action." + taskAction),
            isNotificationHidden: true,
            eventId,
          },
        })
      );
      const err = res[0];
      if (err) {
        this.error.getConfiguration = this.getErrorMessage(err);
        this.loading.getConfiguration = false;
      }
    },
    getConfigurationAborted(taskResult, taskContext) {
      console.error(`${taskContext.action} aborted`, taskResult);
      this.error.getConfiguration = this.$t("error.generic_error");
      this.loading.getConfiguration = false;
    },
    getConfigurationCompleted(taskContext, taskResult) {
      const cfg = (taskResult && taskResult.output) || {};
      this.github_url = cfg.github_url || this.github_url;
      this.saved_github_url = cfg.github_url || "";
      // A new instance starts from the one-click GitHub App
      this.auth_mode = cfg.configured ? cfg.auth_mode : "app";
      this.has_pat = Boolean(cfg.has_pat);
      this.github_app_id = cfg.github_app_id || "";
      this.saved_app_id = this.github_app_id;
      this.github_app_slug = cfg.github_app_slug || "";
      this.github_app_install_url = cfg.github_app_install_url || "";
      this.github_app_settings_url = cfg.github_app_settings_url || "";
      this.github_app_installation_id = cfg.github_app_installation_id || "";
      this.has_private_key = Boolean(cfg.has_private_key);
      this.runner_name = cfg.runner_name || "";
      this.runner_labels = cfg.runner_labels || "self-hosted,linux,x64,ns8";
      this.runner_slots = cfg.runner_slots || 1;
      this.runner_group_id = cfg.runner_group_id || 1;
      this.expose_podman_socket = Boolean(cfg.expose_podman_socket);
      this.job_memory_limit = cfg.job_memory_limit || "4g";
      this.job_cpu_limit = cfg.job_cpu_limit || "2";
      this.shm_size_mb = cfg.shm_size_mb || 512;
      this.cache_max_gb = Number.isInteger(cfg.cache_max_gb)
        ? cfg.cache_max_gb
        : 15;
      this.dependency_cache = cfg.dependency_cache !== false;
      this.dep_cache_max_gb = Number.isInteger(cfg.dep_cache_max_gb)
        ? cfg.dep_cache_max_gb
        : 30;
      this.extra_packages = cfg.extra_packages || "";
      this.tool_cache_mb = cfg.tool_cache_mb || 0;
      this.dep_cache_mb = cfg.dep_cache_mb || 0;
      this.build_cache_mb = cfg.build_cache_mb || 0;
      this.cache_size_mb = cfg.cache_size_mb || 0;
      this.configured = Boolean(cfg.configured);
      this.github_pat = "";
      this.github_app_private_key = "";
      this.loading.getConfiguration = false;
    },
    // An empty field is not valid: Number("") would silently become 0
    isIntegerInRange(value, min, max) {
      const number = Number(value);
      return (
        String(value).trim() !== "" &&
        Number.isInteger(number) &&
        number >= min &&
        number <= max
      );
    },
    areExtraPackagesValid() {
      const names = this.extra_packages.split(/[\s,]+/).filter(Boolean);
      return (
        this.extra_packages.length <= MAX_PACKAGES_LENGTH &&
        new Set(names).size <= MAX_PACKAGES &&
        names.every((name) => PACKAGE_NAME.test(name))
      );
    },
    // Errors inside a closed accordion would not be visible
    showAdvancedErrors() {
      if (ADVANCED_FIELDS.some((field) => this.error[field])) {
        this.$refs.accordion.state = [true];
      }
    },
    validateConfigureModule() {
      this.clearErrors(this);
      this.validationErrorDetails = [];
      let ok = true;
      if (!this.github_url) {
        this.error.github_url = this.$t("settings.github_url_required");
        this.focusElement("github_url");
        ok = false;
      }
      if (this.auth_mode === "pat") {
        if (!this.has_pat && !this.github_pat.trim()) {
          this.error.github_pat = this.$t("settings.github_pat_required");
          if (ok) this.focusElement("github_pat");
          ok = false;
        }
      } else {
        if (!this.github_app_id.trim()) {
          this.error.github_app_id = this.$t("settings.github_app_id_required");
          if (ok) this.focusElement("github_app_id");
          ok = false;
        }
        if (!this.has_private_key && !this.github_app_private_key.trim()) {
          this.error.github_app_private_key = this.$t(
            "settings.github_app_private_key_required"
          );
          ok = false;
        }
        if (!ok) {
          this.manualAppOpen = true;
        }
      }
      if (!this.isIntegerInRange(this.runner_slots, 1, 8)) {
        this.error.runner_slots = this.$t("settings.invalid_runner_slots");
        if (ok) this.focusElement("runner_slots");
        ok = false;
      }
      const shm = Number(this.shm_size_mb);
      if (!Number.isInteger(shm) || shm < 64 || shm > 16384) {
        this.error.shm_size_mb = this.$t("settings.invalid_shm_size");
        if (ok) this.focusElement("shm_size_mb");
        ok = false;
      }
      if (!this.isIntegerInRange(this.cache_max_gb, 0, 1000)) {
        this.error.cache_max_gb = this.$t("settings.invalid_cache_max_gb");
        if (ok) this.focusElement("cache_max_gb");
        ok = false;
      }
      if (!this.isIntegerInRange(this.dep_cache_max_gb, 0, 1000)) {
        this.error.dep_cache_max_gb = this.$t(
          "settings.invalid_dep_cache_max_gb"
        );
        if (ok) this.focusElement("dep_cache_max_gb");
        ok = false;
      }
      if (!this.areExtraPackagesValid()) {
        this.error.extra_packages = this.$t("settings.invalid_extra_packages");
        if (ok) this.focusElement("extra_packages");
        ok = false;
      }
      const group = Number(this.runner_group_id);
      if (!Number.isInteger(group) || group < 1) {
        this.error.runner_group_id = this.$t(
          "settings.invalid_runner_group_id"
        );
        if (ok) this.focusElement("runner_group_id");
        ok = false;
      }
      this.showAdvancedErrors();
      return ok;
    },
    configureModuleData() {
      return {
        github_url: this.github_url.trim(),
        auth_mode: this.auth_mode,
        github_pat: this.github_pat.trim(),
        github_app_id: this.github_app_id.trim(),
        github_app_installation_id: this.github_app_installation_id.trim(),
        github_app_private_key: this.github_app_private_key,
        runner_name: this.runner_name.trim(),
        runner_labels: this.runner_labels.trim(),
        runner_slots: Number(this.runner_slots),
        runner_group_id: Number(this.runner_group_id) || 1,
        expose_podman_socket: this.expose_podman_socket,
        job_memory_limit: this.job_memory_limit.trim(),
        job_cpu_limit: this.job_cpu_limit.trim(),
        shm_size_mb: Number(this.shm_size_mb) || 512,
        cache_max_gb: Number(this.cache_max_gb),
        dependency_cache: this.dependency_cache,
        dep_cache_max_gb: Number(this.dep_cache_max_gb),
        extra_packages: this.extra_packages.trim(),
      };
    },
    configureModuleValidationFailed(validationErrors) {
      this.loading.configureModule = false;
      let focused = false;
      for (const verr of validationErrors || []) {
        const param = verr.parameter || "configureModule";
        if (param in this.error) {
          this.error[param] = this.$t("settings." + verr.error);
          const focusable = [
            "github_url",
            "github_pat",
            "github_app_id",
            "github_app_installation_id",
            "runner_labels",
            "runner_name",
            "runner_slots",
            "runner_group_id",
            "job_cpu_limit",
            "job_memory_limit",
            "shm_size_mb",
            "cache_max_gb",
            "dep_cache_max_gb",
            "extra_packages",
          ];
          if (!focused && focusable.includes(param)) {
            this.focusElement(param);
            focused = true;
          }
        } else {
          this.error.configureModule = this.$t("settings." + verr.error);
        }
      }
      this.showAdvancedErrors();
    },
    async configureModule() {
      if (!this.validateConfigureModule()) {
        return;
      }
      this.loading.configureModule = true;
      this.error.configureModule = "";
      const taskAction = "configure-module";
      const eventId = this.getUuid();
      this.core.$root.$once(
        `${taskAction}-aborted-${eventId}`,
        this.configureModuleAborted
      );
      this.core.$root.$once(
        `${taskAction}-validation-failed-${eventId}`,
        this.configureModuleValidationFailed
      );
      this.core.$root.$once(
        `${taskAction}-completed-${eventId}`,
        this.configureModuleCompleted
      );
      const res = await to(
        this.createModuleTaskForApp(this.instanceName, {
          action: taskAction,
          data: this.configureModuleData(),
          extra: {
            title: this.$t("settings.instance_configuration", {
              instance: this.instanceName,
            }),
            description: this.$t("settings.configuring"),
            eventId,
          },
        })
      );
      const err = res[0];
      if (err) {
        console.error(`error creating task ${taskAction}`, err);
        this.error.configureModule = this.getErrorMessage(err);
        this.loading.configureModule = false;
      }
    },
    configureModuleAborted(taskResult, taskContext) {
      console.error(`${taskContext.action} aborted`, taskResult);
      this.error.configureModule = this.$t("error.generic_error");
      this.loading.configureModule = false;
    },
    configureModuleCompleted() {
      this.loading.configureModule = false;
      this.github_pat = "";
      this.github_app_private_key = "";
      this.connection = null;
      this.getConfiguration();
      this.$refs.status.poll();
    },
    onRunnerStatus(status) {
      this.runnerPhase = status.phase;
    },
    onAppCreated() {
      this.connection = null;
      this.getConfiguration();
      this.$refs.status.poll();
    },
    async checkConnection() {
      this.loading.checkConnection = true;
      this.error.checkConnection = "";
      this.connection = null;
      try {
        const result = await this.runAction("check-connection");
        // An App configured by hand gets its links here
        if (result.app.slug) {
          this.github_app_slug = result.app.slug;
          this.github_app_install_url = result.app.install_url;
          this.github_app_settings_url = result.app.settings_url;
        }
        if (result.ok) {
          this.connection = result;
        } else {
          this.error.checkConnection = result.message;
        }
      } catch (e) {
        this.error.checkConnection = e.message;
      }
      this.loading.checkConnection = false;
    },
    formatSize(mb) {
      const value = Number(mb) || 0;
      if (value >= 1024) {
        return `${(value / 1024).toFixed(2)} GB`;
      }
      return `${value} MB`;
    },
    askClearCache() {
      this.error.clearCache = "";
      this.clearCacheRefused = false;
      this.clearCacheModalVisible = true;
    },
    async clearCache() {
      this.loading.clearCache = true;
      this.error.clearCache = "";
      const taskAction = "clear-cache";
      const eventId = this.getUuid();
      this.core.$root.$once(
        `${taskAction}-aborted-${eventId}`,
        this.clearCacheAborted
      );
      this.core.$root.$once(
        `${taskAction}-completed-${eventId}`,
        this.clearCacheCompleted
      );
      const res = await to(
        this.createModuleTaskForApp(this.instanceName, {
          action: taskAction,
          data: {},
          extra: {
            title: this.$t("action.clear-cache"),
            description: this.$t("settings.clearing_cache_description"),
            // The task succeeds also when it refuses to clear the caches:
            // clearCacheCompleted() shows the real result
            isNotificationHidden: true,
            eventId,
          },
        })
      );
      const err = res[0];
      if (err) {
        console.error(`error creating task ${taskAction}`, err);
        this.error.clearCache = this.getErrorMessage(err);
        this.loading.clearCache = false;
      }
    },
    clearCacheAborted(taskResult, taskContext) {
      console.error(`${taskContext.action} aborted`, taskResult);
      this.error.clearCache = this.$t("error.generic_error");
      this.loading.clearCache = false;
    },
    clearCacheCompleted(taskContext, taskResult) {
      this.loading.clearCache = false;
      this.clearCacheModalVisible = false;
      const result = (taskResult && taskResult.output) || {};
      if (result.job_running) {
        this.clearCacheRefused = true;
        return;
      }
      // Some caches may be cleared also when there are errors
      this.getConfiguration();
      if (result.errors && result.errors.length) {
        this.error.clearCache = result.errors.join(" ");
        return;
      }
      this.createNotificationForApp({
        title: this.$t("settings.cache_cleared_title"),
        description: this.$t("settings.cache_cleared_description"),
        type: "success",
      });
    },
  },
};
</script>

<style scoped lang="scss">
@import "../styles/carbon-utils";

.mg-bottom-md {
  margin-bottom: $spacing-05;
}
.mg-bottom-sm {
  margin-bottom: $spacing-03;
}
.mg-bottom-lg {
  margin-bottom: $spacing-07;
}
.mg-top-md {
  margin-top: $spacing-05;
}
.field-link {
  margin-top: $spacing-03;
  margin-bottom: $spacing-05;
}
.maxwidth {
  max-width: 42rem;
}
.toggle-helper {
  font-size: 0.75rem;
  margin-bottom: $spacing-06;
}
.radio-group-wrapper {
  margin-top: $spacing-05;
}
.invalid-text {
  color: #da1e28;
  font-size: 0.75rem;
  margin-top: 0.25rem;
}
</style>
