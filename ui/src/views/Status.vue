<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("status.title") }}</h2>
      </cv-column>
    </cv-row>

    <cv-row v-if="error.getStatus">
      <cv-column>
        <NsInlineNotification
          kind="error"
          :title="$t('action.get-status')"
          :description="error.getStatus"
          :showCloseButton="false"
        />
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
        <RunnerStatusTile :githubUrl="config.github_url" @update="onRunner" />
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column :md="4" :max="4">
        <NsInfoCard
          light
          :title="$t('status.target')"
          :description="config.github_url || $t('status.not_configured')"
          :icon="Connect32"
          :loading="loading.getConfiguration"
          class="full-height"
        >
          <template slot="content">
            <p class="muted">
              {{ $t("status.scope") }}:
              {{ scopeLabel }}
            </p>
          </template>
        </NsInfoCard>
      </cv-column>
      <cv-column :md="4" :max="4">
        <NsInfoCard
          light
          :title="$t('status.jobs')"
          :description="String(runner.jobs_total)"
          :icon="Cube32"
          :loading="loading.getConfiguration"
          class="full-height"
        >
          <template slot="content">
            <p class="muted break-word">
              {{ $t("status.jobs_failed", { count: runner.jobs_failed }) }}
            </p>
          </template>
        </NsInfoCard>
      </cv-column>
      <cv-column :md="4" :max="4">
        <NsInfoCard
          light
          :title="$t('status.authentication')"
          :description="authDescription"
          :icon="Locked32"
          :loading="loading.getConfiguration"
          class="full-height"
        >
          <template slot="content">
            <p class="muted">
              {{
                config.configured
                  ? $t("status.configured")
                  : $t("status.not_configured")
              }}
            </p>
          </template>
        </NsInfoCard>
      </cv-column>
      <cv-column :md="4" :max="4">
        <NsInfoCard
          light
          :title="$t('status.cache')"
          :description="formatSize(config.cache_size_mb)"
          :icon="DataBase32"
          :loading="loading.getConfiguration"
          class="full-height"
        >
          <template slot="content">
            <p class="muted">
              {{ $t("status.tool_cache") }}:
              {{ formatSize(config.tool_cache_mb) }} &middot;
              {{ $t("status.dep_cache") }}:
              {{ formatSize(config.dep_cache_mb) }} &middot;
              {{ $t("status.build_cache") }}:
              {{ formatSize(config.build_cache_mb) }}
            </p>
          </template>
        </NsInfoCard>
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column>
        <cv-tile :light="true">
          <h4 class="mg-bottom-sm">{{ $t("status.runner_details") }}</h4>
          <cv-structured-list condensed>
            <template slot="items">
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.runner_name") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{ config.runner_name || $t("status.automatic") }}
                </cv-structured-list-data>
              </cv-structured-list-item>
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.runner_slots") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{ config.runner_slots || 1 }}
                </cv-structured-list-data>
              </cv-structured-list-item>
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.ephemeral_runner") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{ config.last_runner_name || "-" }}
                </cv-structured-list-data>
              </cv-structured-list-item>
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.last_token") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{ formatTime(config.last_token_at) || "-" }}
                </cv-structured-list-data>
              </cv-structured-list-item>
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.labels") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{ config.runner_labels || "-" }}
                </cv-structured-list-data>
              </cv-structured-list-item>
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.version") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{ runner.runner_version || "-" }}
                </cv-structured-list-data>
              </cv-structured-list-item>
              <cv-structured-list-item>
                <cv-structured-list-data>
                  <strong>{{ $t("status.podman_socket") }}</strong>
                </cv-structured-list-data>
                <cv-structured-list-data class="break-word">
                  {{
                    config.expose_podman_socket
                      ? $t("common.enabled")
                      : $t("common.disabled")
                  }}
                </cv-structured-list-data>
              </cv-structured-list-item>
            </template>
          </cv-structured-list>
          <NsInlineNotification
            v-if="config.expose_podman_socket"
            kind="warning"
            :title="$t('status.podman_socket_enabled_title')"
            :description="$t('status.podman_socket_enabled_description')"
            :showCloseButton="false"
            class="mg-top-md"
          />
        </cv-tile>
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column class="page-subtitle">
        <h4>{{ $t("status.recent_jobs") }}</h4>
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile :light="true">
          <NsEmptyState
            v-if="!runner.recent_jobs.length"
            :title="$t('status.no_jobs')"
          />
          <cv-structured-list v-else>
            <template slot="headings">
              <cv-structured-list-heading>{{
                $t("status.job")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading v-if="runner.runner_slots > 1">{{
                $t("status.slot")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading>{{
                $t("status.result")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading>{{
                $t("status.started")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading>{{
                $t("status.finished")
              }}</cv-structured-list-heading>
            </template>
            <template slot="items">
              <cv-structured-list-item
                v-for="job in runner.recent_jobs"
                :key="[job.slot, job.started_at, job.name].join()"
              >
                <cv-structured-list-data class="break-word">{{
                  job.name
                }}</cv-structured-list-data>
                <cv-structured-list-data v-if="runner.runner_slots > 1">{{
                  job.slot
                }}</cv-structured-list-data>
                <cv-structured-list-data>
                  <NsTag
                    :kind="job.result === 'Succeeded' ? 'green' : 'red'"
                    :label="job.result"
                  />
                </cv-structured-list-data>
                <cv-structured-list-data>{{
                  formatTime(job.started_at)
                }}</cv-structured-list-data>
                <cv-structured-list-data>{{
                  formatTime(job.finished_at)
                }}</cv-structured-list-data>
              </cv-structured-list-item>
            </template>
          </cv-structured-list>
        </cv-tile>
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column class="page-subtitle">
        <h4>{{ $tc("status.services", 2) }}</h4>
      </cv-column>
    </cv-row>
    <cv-row v-if="!loading.getStatus">
      <cv-column v-if="!status.services.length">
        <cv-tile :light="true">
          <NsEmptyState :title="$t('status.no_services')" />
        </cv-tile>
      </cv-column>
      <cv-column
        v-else
        v-for="(service, index) in status.services"
        :key="index"
        :md="4"
        :max="4"
      >
        <NsSystemdServiceCard
          light
          class="full-height"
          :serviceName="service.name"
          :active="service.active"
          :failed="service.failed"
          :enabled="service.enabled"
          :icon="Cube32"
        />
      </cv-column>
    </cv-row>
    <cv-row v-else>
      <cv-column :md="4" :max="4">
        <cv-tile :light="true">
          <cv-skeleton-text :paragraph="true" :line-count="4" />
        </cv-tile>
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column class="page-subtitle">
        <h4>{{ $tc("status.app_images", 2) }}</h4>
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile :light="true">
          <div v-if="!loading.getStatus">
            <NsEmptyState
              v-if="!status.images.length"
              :title="$t('status.no_images')"
            />
            <cv-structured-list v-else>
              <template slot="headings">
                <cv-structured-list-heading>{{
                  $t("status.name")
                }}</cv-structured-list-heading>
                <cv-structured-list-heading>{{
                  $t("status.size")
                }}</cv-structured-list-heading>
                <cv-structured-list-heading>{{
                  $t("status.created")
                }}</cv-structured-list-heading>
              </template>
              <template slot="items">
                <cv-structured-list-item
                  v-for="(image, index) in status.images"
                  :key="index"
                >
                  <cv-structured-list-data class="break-word">{{
                    image.name
                  }}</cv-structured-list-data>
                  <cv-structured-list-data>{{
                    image.size
                  }}</cv-structured-list-data>
                  <cv-structured-list-data class="break-word">{{
                    image.created
                  }}</cv-structured-list-data>
                </cv-structured-list-item>
              </template>
            </cv-structured-list>
          </div>
          <cv-skeleton-text v-else :paragraph="true" :line-count="5" />
        </cv-tile>
      </cv-column>
    </cv-row>

    <cv-row>
      <cv-column class="page-subtitle">
        <h4>{{ $tc("status.app_volumes", 2) }}</h4>
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile :light="true">
          <div v-if="!loading.getStatus">
            <NsEmptyState
              v-if="!status.volumes.length"
              :title="$t('status.no_volumes')"
            />
            <cv-structured-list v-else>
              <template slot="headings">
                <cv-structured-list-heading>{{
                  $t("status.name")
                }}</cv-structured-list-heading>
                <cv-structured-list-heading>{{
                  $t("status.mount")
                }}</cv-structured-list-heading>
                <cv-structured-list-heading>{{
                  $t("status.created")
                }}</cv-structured-list-heading>
              </template>
              <template slot="items">
                <cv-structured-list-item
                  v-for="(volume, index) in status.volumes"
                  :key="index"
                >
                  <cv-structured-list-data>{{
                    volume.name
                  }}</cv-structured-list-data>
                  <cv-structured-list-data class="break-word">{{
                    volume.mount
                  }}</cv-structured-list-data>
                  <cv-structured-list-data class="break-word">{{
                    volume.created
                  }}</cv-structured-list-data>
                </cv-structured-list-item>
              </template>
            </cv-structured-list>
          </div>
          <cv-skeleton-text v-else :paragraph="true" :line-count="5" />
        </cv-tile>
      </cv-column>
    </cv-row>
  </cv-grid>
</template>

<script>
import to from "await-to-js";
import { mapState } from "vuex";
import {
  QueryParamService,
  TaskService,
  IconService,
  UtilService,
  PageTitleService,
} from "@nethserver/ns8-ui-lib";
import RunnerStatusTile from "../components/RunnerStatusTile";

export default {
  name: "Status",
  components: { RunnerStatusTile },
  mixins: [
    TaskService,
    QueryParamService,
    IconService,
    UtilService,
    PageTitleService,
  ],
  pageTitle() {
    return this.$t("status.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "status" },
      urlCheckInterval: null,
      config: {
        github_url: "",
        scope: "",
        auth_mode: "pat",
        has_pat: false,
        has_private_key: false,
        runner_name: "",
        runner_labels: "",
        runner_slots: 1,
        expose_podman_socket: false,
        tool_cache_mb: 0,
        dep_cache_mb: 0,
        build_cache_mb: 0,
        cache_size_mb: 0,
        configured: false,
        last_token_at: "",
        last_runner_name: "",
      },
      runner: {
        runner_version: "",
        runner_slots: 1,
        recent_jobs: [],
        jobs_total: 0,
        jobs_failed: 0,
      },
      status: {
        services: [],
        images: [],
        volumes: [],
      },
      loading: {
        getStatus: false,
        getConfiguration: false,
      },
      error: {
        getStatus: "",
        getConfiguration: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    scopeLabel() {
      if (this.config.scope === "repository") {
        return this.$t("settings.scope_repository");
      }
      if (this.config.scope === "organization") {
        return this.$t("settings.scope_organization");
      }
      return "-";
    },
    authDescription() {
      if (this.config.auth_mode === "app") {
        return this.$t("status.auth_mode_app");
      }
      return this.$t("status.auth_mode_pat");
    },
  },
  created() {
    this.getStatus();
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
    onRunner(status) {
      this.runner = status;
    },
    formatTime(value) {
      const date = value && new Date(value);
      return date && !isNaN(date) ? date.toLocaleString() : "";
    },
    formatSize(mb) {
      const value = Number(mb) || 0;
      if (value >= 1024) {
        return `${(value / 1024).toFixed(2)} GB`;
      }
      return `${value} MB`;
    },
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
      this.config = (taskResult && taskResult.output) || this.config;
      this.loading.getConfiguration = false;
    },
    async getStatus() {
      this.loading.getStatus = true;
      this.error.getStatus = "";
      const taskAction = "get-status";
      const eventId = this.getUuid();
      this.core.$root.$once(
        `${taskAction}-aborted-${eventId}`,
        this.getStatusAborted
      );
      this.core.$root.$once(
        `${taskAction}-completed-${eventId}`,
        this.getStatusCompleted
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
        this.error.getStatus = this.getErrorMessage(err);
        this.loading.getStatus = false;
      }
    },
    getStatusAborted(taskResult, taskContext) {
      console.error(`${taskContext.action} aborted`, taskResult);
      this.error.getStatus = this.$t("error.generic_error");
      this.loading.getStatus = false;
    },
    getStatusCompleted(taskContext, taskResult) {
      this.status = (taskResult && taskResult.output) || this.status;
      this.loading.getStatus = false;
    },
  },
};
</script>

<style scoped lang="scss">
@import "../styles/carbon-utils";

.full-height {
  height: 100%;
}
.mg-bottom-sm {
  margin-bottom: $spacing-03;
}
.mg-top-md {
  margin-top: $spacing-05;
}
.muted {
  color: $text-02;
}
.break-word {
  word-wrap: break-word;
  max-width: 30vw;
}
</style>
