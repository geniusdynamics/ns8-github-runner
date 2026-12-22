//
// Copyright (C) 2026 Genius Dynamics
// SPDX-License-Identifier: GPL-3.0-or-later
//

// Links to the GitHub pages an administrator needs while configuring the
// runner, computed from the repository or organization URL in the form.

const SEGMENT = /^[A-Za-z0-9._-]+$/;

// Page of this module that GitHub sends the browser back to
export const CALLBACK_PAGE = "github-app-callback.html";

// Parse a runner target. Return null when the URL is not usable yet.
export function parseTarget(text) {
  let raw = (text || "").trim();
  if (!raw) {
    return null;
  }
  if (!raw.includes("://")) {
    raw = "https://" + raw;
  }
  let url;
  try {
    url = new URL(raw);
  } catch (e) {
    return null;
  }
  const parts = url.pathname.split("/").filter(Boolean);
  if (!["https:", "http:"].includes(url.protocol) || !parts.length) {
    return null;
  }
  if (parts.length > 2 || parts.some((p) => !SEGMENT.test(p))) {
    return null;
  }
  const isGithubCom = ["github.com", "www.github.com"].includes(url.hostname);
  return {
    web: isGithubCom ? "https://github.com" : url.origin,
    owner: parts[0],
    repo: parts[1] ? parts[1].replace(/\.git$/i, "") : "",
    scope: parts[1] ? "repository" : "organization",
  };
}

// New fine-grained token page, with owner and permission already filled in
export function newTokenUrl(target, instanceName) {
  const params = new URLSearchParams({
    name: `NS8 ${instanceName}`.substring(0, 40),
    description: `Registers the NethServer 8 runner ${instanceName}`,
    target_name: target.owner,
    expires_in: "90",
  });
  params.set(
    target.scope === "repository"
      ? "administration"
      : "organization_self_hosted_runners",
    "write"
  );
  return `${target.web}/settings/personal-access-tokens/new?${params}`;
}

// Page that lists the runners of the target
export function runnersUrl(target) {
  return target.scope === "repository"
    ? `${target.web}/${target.owner}/${target.repo}/settings/actions/runners`
    : `${target.web}/organizations/${target.owner}/settings/actions/runners`;
}
