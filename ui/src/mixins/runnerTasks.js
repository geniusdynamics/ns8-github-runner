//
// Copyright (C) 2026 Genius Dynamics
// SPDX-License-Identifier: GPL-3.0-or-later
//
import to from "await-to-js";
import { mapState } from "vuex";
import { TaskService, UtilService } from "@nethserver/ns8-ui-lib";

export default {
  mixins: [TaskService, UtilService],
  computed: {
    ...mapState(["instanceName", "core"]),
  },
  methods: {
    // Run a module action and return its output. It throws an Error with the
    // validation code of the backend in the "code" property, if any.
    runAction(action, data) {
      const root = this.core.$root;
      const eventId = this.getUuid();
      return new Promise((resolve, reject) => {
        const handlers = {
          completed: (taskContext, taskResult) =>
            resolve((taskResult && taskResult.output) || {}),
          aborted: (taskResult) => {
            console.error(`${action} aborted`, taskResult);
            reject(new Error(this.$t("error.generic_error")));
          },
          "validation-failed": (errors) => {
            const code = (errors && errors[0] && errors[0].error) || "";
            const key = "github_error." + code;
            const error = new Error(
              this.$te(key) || this.$te(key, "en")
                ? this.$t(key)
                : this.$t("error.validation_error")
            );
            error.code = code;
            reject(error);
          },
        };
        for (const outcome in handlers) {
          root.$once(`${action}-${outcome}-${eventId}`, (...args) => {
            for (const other in handlers) {
              root.$off(`${action}-${other}-${eventId}`);
            }
            handlers[outcome](...args);
          });
        }
        to(
          this.createModuleTaskForApp(this.instanceName, {
            action,
            data: data || {},
            extra: {
              title: this.$t("action." + action),
              isNotificationHidden: true,
              eventId,
            },
          })
        ).then(([err]) => {
          if (err) {
            reject(new Error(this.getErrorMessage(err)));
          }
        });
      });
    },
  },
};
