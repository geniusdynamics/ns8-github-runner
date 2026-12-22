<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <div class="mg-bottom-md">
    <NsInlineNotification
      v-if="error"
      kind="error"
      :title="$t('github_app.failed')"
      :description="error"
      :showCloseButton="false"
    />
    <NsInlineNotification
      v-if="step === 'saving'"
      kind="info"
      :title="$t('github_app.saving')"
      :showCloseButton="false"
      loading
    />

    <!-- Created: it must be installed on the target before it can be used -->
    <NsInlineNotification
      v-else-if="phase === 'waiting_app'"
      kind="info"
      :title="$t('github_app.install_title')"
      :description="$t('github_app.install_description', { target: savedUrl })"
      :showCloseButton="false"
    />
    <NsInlineNotification
      v-else-if="connected"
      kind="success"
      :title="$t('github_app.connected', { name: slug || appId })"
      :showCloseButton="false"
    />
    <p v-else-if="step === 'github'" class="mg-bottom-md">
      {{ $t("github_app.waiting") }}
    </p>
    <p v-else class="mg-bottom-md">
      {{
        scope === "organization"
          ? $t("github_app.create_description_organization")
          : $t("github_app.create_description_repository")
      }}
    </p>

    <div class="actions">
      <NsButton
        v-if="phase === 'waiting_app' && installUrl"
        kind="primary"
        type="button"
        :icon="Launch20"
        @click="open(installUrl)"
        >{{ $t("github_app.install") }}</NsButton
      >
      <NsButton
        v-if="!hasApp || replacing || step === 'github'"
        kind="primary"
        type="button"
        :icon="Launch20"
        :loading="step === 'preparing'"
        :disabled="
          disabled || !target || ['preparing', 'saving'].includes(step)
        "
        @click="create"
        >{{ $t("github_app.create") }}</NsButton
      >
      <NsButton
        v-else-if="step !== 'saving'"
        kind="ghost"
        type="button"
        @click="replacing = true"
        >{{ $t("github_app.create_another") }}</NsButton
      >
      <a
        v-if="settingsUrl"
        :href="settingsUrl"
        class="bx--link"
        target="_blank"
        rel="noopener noreferrer"
        >{{ $t("github_app.open_settings") }}</a
      >
    </div>
    <p v-if="!target" class="hint">{{ $t("settings.enter_url_first") }}</p>
    <p v-else-if="popupBlocked" class="hint">
      {{ $t("github_app.popup_blocked") }}
    </p>
  </div>
</template>

<script>
import { IconService } from "@nethserver/ns8-ui-lib";
import runnerTasks from "../mixins/runnerTasks";
import { CALLBACK_PAGE, parseTarget } from "../lib/github";

// The code of GitHub expires after one hour
const CALLBACK_TTL = 3600 * 1000;

export default {
  name: "GithubAppSetup",
  mixins: [IconService, runnerTasks],
  props: {
    // URL in the form, and URL the runner is using
    githubUrl: { type: String, default: "" },
    savedUrl: { type: String, default: "" },
    appId: { type: String, default: "" },
    hasPrivateKey: { type: Boolean, default: false },
    slug: { type: String, default: "" },
    installUrl: { type: String, default: "" },
    settingsUrl: { type: String, default: "" },
    // Phase of the runner
    phase: { type: String, default: "" },
    disabled: { type: Boolean, default: false },
  },
  data() {
    return {
      // "", preparing, github (the browser is there), saving
      step: "",
      error: "",
      replacing: false,
      popupBlocked: false,
    };
  },
  computed: {
    target() {
      return parseTarget(this.githubUrl);
    },
    scope() {
      return this.target ? this.target.scope : "";
    },
    hasApp() {
      return Boolean(this.appId && this.hasPrivateKey);
    },
    connected() {
      return this.hasApp && ["idle", "busy"].includes(this.phase);
    },
    storageKey() {
      return "ns8-github-app-callback:" + this.instanceName;
    },
  },
  created() {
    window.addEventListener("storage", this.onStorage);
    // GitHub may have answered while this page was closed
    this.readCallback();
  },
  beforeDestroy() {
    window.removeEventListener("storage", this.onStorage);
  },
  methods: {
    open(url) {
      window.open(url, "_blank", "noopener");
    },
    async create() {
      this.error = "";
      this.popupBlocked = false;
      // Open the tab now: after an await, browsers take it for a popup
      const name = "ns8-github-app-" + this.instanceName;
      const tab = window.open("about:blank", name);
      this.popupBlocked = !tab;
      this.step = "preparing";
      try {
        const form = await this.runAction("prepare-github-app", {
          github_url: this.githubUrl,
          redirect_url: new URL(CALLBACK_PAGE, window.location.href).href,
        });
        if (tab) {
          this.postToGithub(form, name);
        }
        this.step = tab ? "github" : "";
      } catch (e) {
        if (tab) {
          tab.close();
        }
        this.error = e.message;
        this.step = "";
      }
    },
    postToGithub(data, name) {
      const form = document.createElement("form");
      form.method = "post";
      form.action = data.action_url;
      form.target = name;
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "manifest";
      input.value = data.manifest;
      form.appendChild(input);
      document.body.appendChild(form);
      form.submit();
      form.remove();
    },
    onStorage(event) {
      if (event.key === this.storageKey && event.newValue) {
        this.readCallback();
      }
    },
    async readCallback() {
      const raw = window.localStorage.getItem(this.storageKey);
      if (!raw) {
        return;
      }
      window.localStorage.removeItem(this.storageKey);
      let message = {};
      try {
        message = JSON.parse(raw) || {};
      } catch (e) {
        console.warn("Unreadable GitHub App callback", e);
      }
      if (!message.code || Date.now() - message.time > CALLBACK_TTL) {
        // After an installation the runner connects by itself
        return;
      }
      this.error = "";
      this.step = "saving";
      try {
        await this.runAction("complete-github-app", {
          code: message.code,
          state: message.state,
        });
        this.replacing = false;
        this.$emit("created");
      } catch (e) {
        this.error = e.message;
      }
      this.step = "";
    },
  },
};
</script>

<style scoped lang="scss">
@import "../styles/carbon-utils";

.actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: $spacing-05;
}
.mg-bottom-md {
  margin-bottom: $spacing-05;
}
.hint {
  margin-top: $spacing-03;
  color: $text-02;
}
</style>
