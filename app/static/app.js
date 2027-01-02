(() => {
  const topicsRoot = document.getElementById("topics-list");
  if (!topicsRoot) {
    return;
  }

  const topicsUrl = topicsRoot.dataset.topicsUrl;
  const refreshIntervalSeconds = Number(topicsRoot.dataset.refreshIntervalSeconds || "0");
  const artifactCache = new Map();
  let refreshInFlight = false;

  function setFormError(form, message) {
    let errorEl = document.getElementById("submit-form-error");
    if (!message) {
      if (errorEl) {
        errorEl.remove();
      }
      return;
    }
    if (!errorEl) {
      errorEl = document.createElement("p");
      errorEl.id = "submit-form-error";
      errorEl.className = "error form-error";
      errorEl.setAttribute("role", "alert");
      form.parentNode.insertBefore(errorEl, form);
    }
    errorEl.textContent = message;
  }

  function renderArtifactText(container, text) {
    const pre = document.createElement("pre");
    pre.className = "artifact-text";
    pre.textContent = text;
    container.replaceChildren(pre);
  }

  async function loadArtifact(details) {
    const url = details.dataset.artifactUrl;
    const key = details.dataset.artifactKey;
    const body = details.querySelector("[data-artifact-body]");
    if (!url || !body || details.dataset.artifactState === "loading" || details.dataset.artifactState === "loaded") {
      return;
    }
    if (key && artifactCache.has(key)) {
      details.dataset.artifactState = "loaded";
      renderArtifactText(body, artifactCache.get(key));
      return;
    }
    details.dataset.artifactState = "loading";
    body.textContent = "Loading...";
    try {
      const response = await fetch(url, {
        headers: {
          Accept: "text/markdown, text/plain",
        },
      });
      if (!response.ok) {
        throw new Error(`Failed to load artifact: ${response.status}`);
      }
      const text = await response.text();
      if (key) {
        artifactCache.set(key, text);
      }
      details.dataset.artifactState = "loaded";
      renderArtifactText(body, text);
    } catch (error) {
      console.warn(error);
      details.dataset.artifactState = "error";
      body.textContent = "Unable to load artifact.";
    }
  }

  function isAudioPlaying() {
    return Array.from(topicsRoot.querySelectorAll("audio")).some(
      (audio) => !audio.paused && !audio.ended
    );
  }

  function collectOpenTopicIds() {
    return new Set(
      Array.from(topicsRoot.querySelectorAll("details[data-topic-id][open]"), (element) => element.dataset.topicId)
    );
  }

  function restoreOpenTopicIds(openTopicIds) {
    for (const element of topicsRoot.querySelectorAll("details[data-topic-id]")) {
      element.open = openTopicIds.has(element.dataset.topicId);
    }
  }

  function collectOpenArtifacts() {
    return new Set(
      Array.from(
        topicsRoot.querySelectorAll("details[data-artifact-key][open]"),
        (element) => element.dataset.artifactKey
      )
    );
  }

  function restoreOpenArtifacts(openArtifacts) {
    for (const element of topicsRoot.querySelectorAll("details[data-artifact-key]")) {
      if (openArtifacts.has(element.dataset.artifactKey)) {
        element.open = true;
        loadArtifact(element);
      }
    }
  }

  async function refreshTopics(force = false) {
    if (!topicsUrl || refreshInFlight || (!force && isAudioPlaying())) {
      return;
    }
    refreshInFlight = true;
    try {
      const response = await fetch(topicsUrl, {
        headers: {
          "X-Requested-With": "XMLHttpRequest",
          "Cache-Control": "no-cache",
        },
      });
      if (!response.ok) {
        throw new Error(`Failed to refresh topics: ${response.status}`);
      }
      const openTopicIds = collectOpenTopicIds();
      const openArtifacts = collectOpenArtifacts();
      topicsRoot.innerHTML = await response.text();
      restoreOpenTopicIds(openTopicIds);
      restoreOpenArtifacts(openArtifacts);
    } catch (error) {
      console.warn(error);
    } finally {
      refreshInFlight = false;
    }
  }

  async function submitAsyncForm(form) {
    setFormError(form, null);
    const response = await fetch(form.action, {
      method: (form.method || "POST").toUpperCase(),
      body: new FormData(form),
      headers: {
        "X-Requested-With": "XMLHttpRequest",
      },
    });
    if (!response.ok) {
      if (response.status === 422) {
        let payload = null;
        try {
          payload = await response.json();
        } catch (error) {
          payload = null;
        }
        const message = payload && typeof payload.error === "string" ? payload.error : "Please fix the form and try again.";
        setFormError(form, message);
        return;
      }
      throw new Error(`Request failed: ${response.status}`);
    }
    if (form.dataset.resetOnSuccess === "true") {
      form.reset();
    }
    artifactCache.clear();
    setFormError(form, null);
    await refreshTopics(true);
  }

  topicsRoot.addEventListener(
    "toggle",
    (event) => {
      const target = event.target;
      if (target instanceof Element && target.matches("details[data-artifact-url]") && target.open) {
        loadArtifact(target);
      }
    },
    true
  );

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) {
      return;
    }
    if (form.dataset.async !== "true") {
      return;
    }
    event.preventDefault();
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      return;
    }
    submitAsyncForm(form).catch((error) => {
      console.warn(error);
      window.location.reload();
    });
  });

  if (refreshIntervalSeconds > 0) {
    window.setInterval(refreshTopics, refreshIntervalSeconds * 1000);
  }
})();
