<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-tile :light="true">
    <div class="header">
      <h4>{{ $t("runner.title") }}</h4>
      <NsTag
        v-if="status"
        :kind="tagKind(status.phase)"
        :label="$t('runner.phase_' + status.phase)"
      />
    </div>
    <cv-skeleton-text v-if="!status && !error" :paragraph="true" />
    <NsInlineNotification
      v-if="error"
      kind="error"
      :title="$t('action.get-runner-status')"
      :description="error"
      :showCloseButton="false"
    />
    <template v-if="status">
      <template v-if="slots.length > 1">
        <p class="mg-bottom-sm">
          {{
            $t("runner.slots_busy", {
              busy: busySlots.length,
              total: slots.length,
            })
          }}
        </p>
        <cv-structured-list condensed class="slots">
          <template slot="headings">
            <cv-structured-list-heading>{{
              $t("runner.slot")
            }}</cv-structured-list-heading>
            <cv-structured-list-heading>{{
              $t("runner.slot_status")
            }}</cv-structured-list-heading>
            <cv-structured-list-heading>{{
              $t("runner.slot_details")
            }}</cv-structured-list-heading>
          </template>
          <template slot="items">
            <cv-structured-list-item v-for="slot in slots" :key="slot.slot">
              <cv-structured-list-data>{{ slot.slot }}</cv-structured-list-data>
              <cv-structured-list-data>
                <NsTag
                  :kind="tagKind(slot.phase)"
                  :label="$t('runner.phase_' + slot.phase)"
                />
              </cv-structured-list-data>
              <cv-structured-list-data class="slot-details">
                {{ slotDetails(slot) }}
                <div v-if="formatTime(slot.since)" class="muted">
                  {{ $t("runner.since", { time: formatTime(slot.since) }) }}
                </div>
                <div v-if="nextRetry(slot)">
                  {{ $t("runner.next_retry", { time: nextRetry(slot) }) }}
                </div>
              </cv-structured-list-data>
            </cv-structured-list-item>
          </template>
        </cv-structured-list>
      </template>
      <p v-else class="mg-bottom-sm">
        {{ $t("runner.description_" + status.phase, { job: jobName }) }}
        <span v-if="since" class="muted">{{
          $t("runner.since", { time: since })
        }}</span>
      </p>
      <template v-if="slots.length <= 1">
        <p v-if="nextRetry(status)" class="mg-bottom-sm">
          {{ $t("runner.next_retry", { time: nextRetry(status) }) }}
        </p>
        <NsInlineNotification
          v-if="problem(status)"
          kind="error"
          :title="$t('runner.problem')"
          :description="problem(status)"
          :showCloseButton="false"
        />
        <NsInlineNotification
          v-if="notSeen(status)"
          kind="warning"
          :title="$t('runner.not_seen_title')"
          :description="$t('runner.not_seen_description')"
          :showCloseButton="false"
        />
      </template>
      <NsInlineNotification
        v-for="warning in status.warnings"
        :key="warning"
        kind="warning"
        :title="$t('runner.' + warning)"
        :description="$t('runner.limit_unavailable_description')"
        :showCloseButton="false"
      />
      <div class="actions">
        <NsButton
          v-if="status.configured"
          kind="tertiary"
          size="small"
          type="button"
          :icon="Restart20"
          :loading="restarting"
          :disabled="restarting"
          @click="askRestart"
          >{{
            status.phase === "error" || status.phase === "stopped"
              ? $t("runner.retry_now")
              : $t("runner.restart")
          }}</NsButton
        >
        <a
          v-if="githubLink"
          :href="githubLink"
          class="bx--link"
          target="_blank"
          rel="noopener noreferrer"
          >{{ $t("runner.open_github") }}</a
        >
      </div>
    </template>
    <NsModal
      kind="danger"
      size="default"
      :visible="restartModalVisible"
      @modal-hidden="restartModalVisible = false"
      @primary-click="restart"
    >
      <template slot="title">{{ $t("runner.restart") }}</template>
      <template slot="content">
        <p v-if="slots.length > 1">
          {{ $t("runner.restart_busy_slots", { jobs: busyJobs }) }}
        </p>
        <p v-else>{{ $t("runner.restart_busy", { job: jobName }) }}</p>
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{ $t("runner.restart") }}</template>
    </NsModal>
  </cv-tile>
</template>

<script>
import { IconService } from "@nethserver/ns8-ui-lib";
import runnerTasks from "../mixins/runnerTasks";
import { parseTarget, runnersUrl } from "../lib/github";

const POLL_INTERVAL = 5000;

export default {
  name: "RunnerStatusTile",
  mixins: [IconService, runnerTasks],
  props: {
    // Saved repository or organization URL
    githubUrl: { type: String, default: "" },
  },
  data() {
    return {
      status: null,
      error: "",
      restarting: false,
      restartModalVisible: false,
      timer: null,
      destroyed: false,
    };
  },
  computed: {
    slots() {
      return (this.status && this.status.slots) || [];
    },
    busySlots() {
      return this.slots.filter((slot) => slot.phase === "busy");
    },
    busyJobs() {
      return this.busySlots.map((slot) => this.slotJob(slot)).join(", ");
    },
    jobName() {
      const job = this.status && this.status.job;
      return (job && job.name) || "";
    },
    since() {
      return this.formatTime(this.status.since);
    },
    githubLink() {
      const target = parseTarget(this.githubUrl);
      return target && runnersUrl(target);
    },
  },
  created() {
    this.poll();
  },
  beforeDestroy() {
    this.destroyed = true;
    clearTimeout(this.timer);
  },
  methods: {
    // The status of the runner and the status of a slot have the same fields
    nextRetry({ phase, next_retry_at }) {
      return phase === "error" ? this.formatTime(next_retry_at) : "";
    },
    problem({ phase, message, last_error }) {
      if (["error", "reconnecting"].includes(phase)) {
        return message || last_error;
      }
      return ["connecting", "stopped"].includes(phase) ? last_error : "";
    },
    notSeen({ phase, github_status }) {
      return phase === "idle" && ["offline", "missing"].includes(github_status);
    },
    tagKind(phase) {
      const kinds = {
        idle: "green",
        busy: "blue",
        error: "red",
        stopped: "gray",
        not_configured: "gray",
      };
      return kinds[phase] || "purple";
    },
    slotJob(slot) {
      return (
        (slot.job && slot.job.name) ||
        this.$t("runner.slot_number", { slot: slot.slot })
      );
    },
    slotDetails(slot) {
      if (this.notSeen(slot)) {
        return this.$t("runner.not_seen_title") + ".";
      }
      return (
        this.problem(slot) ||
        this.$t("runner.description_" + slot.phase, {
          job: this.slotJob(slot),
        })
      );
    },
    formatTime(value) {
      const date = value && new Date(value);
      return date && !isNaN(date) ? date.toLocaleString() : "";
    },
    async poll() {
      clearTimeout(this.timer);
      if (!document.hidden || !this.status) {
        try {
          const status = await this.runAction("get-runner-status");
          this.status = status;
          this.error = "";
          this.$emit("update", status);
        } catch (e) {
          this.error = e.message;
        }
      }
      if (!this.destroyed) {
        clearTimeout(this.timer);
        this.timer = setTimeout(this.poll, POLL_INTERVAL);
      }
    },
    askRestart() {
      if (this.status.phase === "busy" || this.busySlots.length) {
        this.restartModalVisible = true;
      } else {
        this.restart();
      }
    },
    async restart() {
      this.restartModalVisible = false;
      this.restarting = true;
      try {
        await this.runAction("restart-runner");
        await this.poll();
      } catch (e) {
        this.error = e.message;
      }
      this.restarting = false;
    },
  },
};
</script>

<style scoped lang="scss">
@import "../styles/carbon-utils";

.header {
  display: flex;
  align-items: center;
  gap: $spacing-03;
  margin-bottom: $spacing-05;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: $spacing-05;
  margin-top: $spacing-05;
}
.mg-bottom-sm {
  margin-bottom: $spacing-03;
}
.slots {
  margin-bottom: $spacing-05;
}
.slot-details {
  overflow-wrap: anywhere;
}
.muted {
  color: $text-02;
}
</style>
