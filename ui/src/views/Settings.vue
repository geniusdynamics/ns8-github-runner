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

    <cv-row v-if="configured">
      <cv-column>
        <NsInlineNotification
          :kind="statusNotificationKind"
          :title="$t('settings.status_title')"
          :description="statusDescription"
          :showCloseButton="false"
        />
      </cv-column>
    </cv-row>

    <cv-row v-if="last_error">
      <cv-column>
        <NsInlineNotification
          kind="error"
          :title="$t('settings.last_error_title')"
          :description="last_error"
          :showCloseButton="false"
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
          <cv-form @submit.prevent="configureModule">
            <NsTextInput
              :label="$t('settings.github_url')"
              placeholder="https://github.com/owner/repo"
              v-model.trim="github_url"
              :helper-text="$t('settings.github_url_helper')"
              :invalid-message="error.github_url"
              :disabled="isFormDisabled"
              ref="github_url"
            />

            <div class="radio-group-wrapper mg-bottom-md">
              <label class="bx--label">{{ $t("settings.auth_mode") }}</label>
              <cv-radio-group :vertical="true">
                <cv-radio-button
                  v-model="auth_mode"
                  name="auth_mode"
                  value="pat"
                  :label="$t('settings.auth_mode_pat')"
                  :disabled="isFormDisabled"
                />
                <cv-radio-button
                  v-model="auth_mode"
                  name="auth_mode"
                  value="app"
                  :label="$t('settings.auth_mode_app')"
                  :disabled="isFormDisabled"
                />
              </cv-radio-group>
              <p v-if="error.auth_mode" class="invalid-text">
                {{ error.auth_mode }}
              </p>
            </div>

            <template v-if="auth_mode === 'pat'">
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
              <NsInlineNotification
                kind="info"
                :title="$t('settings.app_permission_title')"
                :description="$t('settings.app_permission_description')"
                :showCloseButton="false"
              />
              <NsTextInput
                :label="$t('settings.github_app_id')"
                placeholder="123456"
                v-model.trim="github_app_id"
                :invalid-message="error.github_app_id"
                :disabled="isFormDisabled"
                ref="github_app_id"
              />
              <NsTextInput
                :label="$t('settings.github_app_installation_id')"
                placeholder="78901234"
                v-model.trim="github_app_installation_id"
                :invalid-message="error.github_app_installation_id"
                :disabled="isFormDisabled"
                ref="github_app_installation_id"
              />
              <div class="bx--form-item mg-bottom-md">
                <cv-text-area
                  :label="$t('settings.github_app_private_key')"
                  v-model.trim="github_app_private_key"
                  :placeholder="
                    has_private_key
                      ? $t('settings.private_key_saved_placeholder')
                      : '-----BEGIN PRIVATE KEY-----'
                  "
                  :helper-text="privateKeyHelper"
                  :disabled="isFormDisabled"
                  :rows="6"
                  class="monospace-textarea"
                  ref="github_app_private_key"
                />
                <p v-if="error.github_app_private_key" class="invalid-text">
                  {{ error.github_app_private_key }}
                </p>
              </div>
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
                    :label="$t('settings.expose_podman_socket')"
                    value="expose_podman_socket"
                    :form-item="true"
                    v-model="expose_podman_socket"
                    :disabled="isFormDisabled"
                    ref="expose_podman_socket"
                  >
                    <template slot="text-left">{{
                      $t("settings.disabled")
                    }}</template>
                    <template slot="text-right">{{
                      $t("settings.enabled")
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
            {{ $t("settings.build_cache") }}: {{ formatSize(build_cache_mb) }})
          </p>
          <NsButton
            kind="danger--tertiary"
            :icon="TrashCan20"
            :loading="loading.clearCache"
            :disabled="
              isFormDisabled || loading.clearCache || cache_size_mb === 0
            "
            @click="clearCacheModalVisible = true"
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

export default {
  name: "Settings",
  mixins: [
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
      scope: "",
      auth_mode: "pat",
      github_pat: "",
      has_pat: false,
      github_app_id: "",
      github_app_installation_id: "",
      github_app_private_key: "",
      has_private_key: false,
      runner_name: "",
      runner_labels: "self-hosted,linux,x64,ns8",
      runner_group_id: 1,
      expose_podman_socket: false,
      job_memory_limit: "4g",
      job_cpu_limit: "2",
      shm_size_mb: 512,
      cache_max_gb: 15,
      tool_cache_mb: 0,
      build_cache_mb: 0,
      cache_size_mb: 0,
      configured: false,
      service_active: false,
      service_state: "",
      last_error: "",
      last_token_at: "",
      last_runner_name: "",
      advancedOpen: false,
      clearCacheModalVisible: false,
      validationErrorDetails: [],
      loading: {
        getConfiguration: false,
        configureModule: false,
        clearCache: false,
      },
      error: {
        getConfiguration: "",
        configureModule: "",
        clearCache: "",
        github_url: "",
        auth_mode: "",
        github_pat: "",
        github_app_id: "",
        github_app_installation_id: "",
        github_app_private_key: "",
        runner_name: "",
        runner_labels: "",
        runner_group_id: "",
        job_cpu_limit: "",
        job_memory_limit: "",
        shm_size_mb: "",
        cache_max_gb: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    isFormDisabled() {
      return (
        this.loading.getConfiguration ||
        this.loading.configureModule ||
        this.loading.clearCache
      );
    },
    scopeLabel() {
      if (this.scope === "repository") {
        return this.$t("settings.scope_repository");
      }
      if (this.scope === "organization") {
        return this.$t("settings.scope_organization");
      }
      return "-";
    },
    statusNotificationKind() {
      if (this.last_error) {
        return "error";
      }
      return this.service_active ? "success" : "warning";
    },
    statusDescription() {
      if (!this.configured) {
        return this.$t("settings.status_not_configured");
      }
      const state = this.service_active
        ? this.$t("settings.status_active")
        : this.$t("settings.status_inactive", {
            state: this.service_state || "unknown",
          });
      let text = this.$t("settings.status_summary", {
        url: this.github_url,
        scope: this.scopeLabel,
        state: state,
      });
      if (this.last_token_at) {
        text +=
          " " +
          this.$t("settings.last_token_at", {
            time: this.last_token_at,
          });
      }
      return text;
    },
    githubPatHelper() {
      const permission = this.$t("settings.github_pat_helper");
      if (this.has_pat) {
        return permission + " " + this.$t("settings.secret_saved_helper");
      }
      return permission;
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
      this.github_url = cfg.github_url || "";
      this.scope = cfg.scope || "";
      this.auth_mode = cfg.auth_mode || "pat";
      this.has_pat = Boolean(cfg.has_pat);
      this.github_app_id = cfg.github_app_id || "";
      this.github_app_installation_id = cfg.github_app_installation_id || "";
      this.has_private_key = Boolean(cfg.has_private_key);
      this.runner_name = cfg.runner_name || "";
      this.runner_labels = cfg.runner_labels || "self-hosted,linux,x64,ns8";
      this.runner_group_id = cfg.runner_group_id || 1;
      this.expose_podman_socket = Boolean(cfg.expose_podman_socket);
      this.job_memory_limit = cfg.job_memory_limit || "4g";
      this.job_cpu_limit = cfg.job_cpu_limit || "2";
      this.shm_size_mb = cfg.shm_size_mb || 512;
      this.cache_max_gb = Number.isInteger(cfg.cache_max_gb)
        ? cfg.cache_max_gb
        : 15;
      this.tool_cache_mb = cfg.tool_cache_mb || 0;
      this.build_cache_mb = cfg.build_cache_mb || 0;
      this.cache_size_mb = cfg.cache_size_mb || 0;
      this.configured = Boolean(cfg.configured);
      this.service_active = Boolean(cfg.service_active);
      this.service_state = cfg.service_state || "";
      this.last_error = cfg.last_error || "";
      this.last_token_at = cfg.last_token_at || "";
      this.last_runner_name = cfg.last_runner_name || "";
      this.github_pat = "";
      this.github_app_private_key = "";
      this.loading.getConfiguration = false;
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
        if (!this.github_app_installation_id.trim()) {
          this.error.github_app_installation_id = this.$t(
            "settings.github_app_installation_id_required"
          );
          if (ok) this.focusElement("github_app_installation_id");
          ok = false;
        }
        if (!this.has_private_key && !this.github_app_private_key.trim()) {
          this.error.github_app_private_key = this.$t(
            "settings.github_app_private_key_required"
          );
          ok = false;
        }
      }
      const shm = Number(this.shm_size_mb);
      if (!Number.isInteger(shm) || shm < 64 || shm > 16384) {
        this.error.shm_size_mb = this.$t("settings.invalid_shm_size");
        if (ok) this.focusElement("shm_size_mb");
        ok = false;
      }
      const cache = Number(this.cache_max_gb);
      if (!Number.isInteger(cache) || cache < 0 || cache > 1000) {
        this.error.cache_max_gb = this.$t("settings.invalid_cache_max_gb");
        if (ok) this.focusElement("cache_max_gb");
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
        runner_group_id: Number(this.runner_group_id) || 1,
        expose_podman_socket: this.expose_podman_socket,
        job_memory_limit: this.job_memory_limit.trim(),
        job_cpu_limit: this.job_cpu_limit.trim(),
        shm_size_mb: Number(this.shm_size_mb) || 512,
        cache_max_gb: Number.isInteger(Number(this.cache_max_gb))
          ? Number(this.cache_max_gb)
          : 15,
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
            "runner_group_id",
            "job_cpu_limit",
            "job_memory_limit",
            "shm_size_mb",
            "cache_max_gb",
          ];
          if (!focused && focusable.includes(param)) {
            this.focusElement(param);
            focused = true;
          }
        } else {
          this.error.configureModule = this.$t("settings." + verr.error);
        }
      }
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
      this.getConfiguration();
    },
    formatSize(mb) {
      const value = Number(mb) || 0;
      if (value >= 1024) {
        return `${(value / 1024).toFixed(2)} GB`;
      }
      return `${value} MB`;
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
      if (result.errors && result.errors.length) {
        this.error.clearCache = result.errors.join("\n");
        return;
      }
      this.createNotification({
        title: this.$t("settings.cache_cleared_title"),
        description: this.$t("settings.cache_cleared_description"),
        type: "success",
      });
      this.getConfiguration();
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
.maxwidth {
  max-width: 42rem;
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
