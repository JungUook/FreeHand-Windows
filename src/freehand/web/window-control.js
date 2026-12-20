// An isolated task. The approval preview lives only for the duration of that one question.
(() => {
  "use strict";
  const launch = $("window-control");
  const ko = navigator.language.startsWith("ko");
  const t = (en, kr) => ko ? kr : en;
  launch.title = t("Window control", "창 제어");
  launch.setAttribute("aria-label", launch.title);
  launch.append(icon("monitor"));
  const endpoint = "/api/window-control/";
  const call = (action, body = {}) => api(endpoint + action, body);
  let opening;  // Closing and reopening the dialog cannot send a second Windows activation while this one is pending.
  const phases = {
    connecting: t("Connecting to ChatGPT…", "ChatGPT 연결 중…"),
    waiting: t("Waiting for a fresh screen…", "다음 화면 확인 대기 중…"),
    focus: t("Bring the selected window to the front.", "선택한 창을 앞으로 가져오세요."),
    thinking: t("Checking the window…", "화면 확인 중…"),
    acting: t("Controlling the window…", "창 조작 중…"),
    approval: t("Review the next action", "다음 동작을 확인하세요"),
    stopping: t("Stopping…", "중지 중…"),
    stopped: t("Stopped", "중지됨"),
    completed: t("Model finished", "모델 응답 완료"),
    error: t("Could not continue", "계속할 수 없습니다"),
  };

  launch.addEventListener("click", async () => {
    let id = "", closed = false, timer, approval, reviewing = false;
    let clearPanel;
    function stop() {
      if (!id) return;
      return fetch(endpoint + "stop", {
        method: "POST", keepalive: true,
        headers: { ...window.freehandAuthHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      }).catch(() => {});
    }
    window.addEventListener("pagehide", stop);
    await openDialog((box, done) => {
      const heading = el("h2", "", launch.title);
      const engines = el("div", "window-engines");
      engines.setAttribute("role", "group");
      engines.setAttribute("aria-label", t("Window control engine", "창 제어 방식"));
      const info = el("p", "window-login");
      let engine, active = false, available = false, requested = false;
      const options = el("div", "terra-options");
      const observers = el("select", "terra-observers");
      for (let n = 0; n <= 3; n++) observers.add(new Option(n || t("Off", "끄기"), n));
      const observerField = el("label", "task-field", t("Read-only observers", "화면 분석 에이전트"));
      observerField.append(observers);
      const loop = Object.assign(el("input", "terra-loop"), { type: "checkbox" });
      const toggle = el("label", "task-tick");
      toggle.append(loop, t("Monitor goal", "목표 감시 루프"));
      const limits = el("div", "task-grid");
      limits.hidden = true;
      const fields = {};
      function limit(name, label, min, max, value) {
        const field = el("label", "task-field", label);
        const input = Object.assign(el("input", "terra-" + name), { type: "number", min, max, value, required: true });
        fields[name] = input;
        field.append(input);
        limits.append(field);
      }
      limit("interval", t("Wait (sec)", "대기 간격(초)"), 1, 300, 5);
      limit("minutes", t("Minutes", "시간 한도(분)"), 1, 30, 5);
      limit("rounds", t("Screen checks", "화면 확인 한도"), 1, 120, 30);
      limit("calls", t("Total model calls", "전체 호출 한도"), 1, 300, 90);
      loop.onchange = () => { limits.hidden = !loop.checked; };
      options.append(observerField, toggle, limits, el("p", "", t(
        "Each observer receives the same window image and uses an extra model call. Only the controller can act.",
        "분석 에이전트마다 같은 창 이미지가 전송되고 호출이 추가됩니다. 실제 입력은 제어 담당만 실행합니다.")));
      function choose(name) {
        engine = name;
        options.hidden = name !== "terra";
        for (const button of engines.children) {
          button.setAttribute("aria-pressed", String(button.dataset.engine === name));
        }
        info.textContent = name === "terra"
          ? t("Uses your ChatGPT sign-in in FreeHand directly.", "FreeHand의 ChatGPT 로그인으로 직접 연결합니다.")
          : t("Uses your ChatGPT sign-in in Codex CLI.", "Codex CLI의 ChatGPT 로그인을 사용합니다.");
      }
      for (const [name, label] of [["codex", "Codex CLI"], ["terra", "GPT-6.1 Terra"]]) {
        const button = el("button", "", label);
        button.dataset.engine = name;
        button.onclick = () => choose(name);
        engines.append(button);
      }
      choose("codex");
      const pick = el("select");
      pick.setAttribute("aria-label", t("Target window", "대상 창"));
      const refresh = el("button", "btn", t("Refresh", "새로고침"));
      const picker = el("div", "window-picker");
      picker.append(pick, refresh);
      const goal = el("textarea");
      goal.placeholder = t("What should happen in this window?", "이 창에서 할 작업을 입력하세요");
      goal.setAttribute("aria-label", t("Goal", "작업 목표"));
      goal.maxLength = 3000;
      goal.rows = 3;
      const hint = el("p", "", t(
        "Only the selected window is shared. Hide sensitive details and keep it in front. " +
          "Review risky or unclear actions here. Press F8 anywhere to stop FreeHand.",
        "선택한 창만 공유합니다. 민감한 정보는 가리고 창을 앞에 두세요. 위험하거나 불확실한 동작은 " +
          "여기서 승인하세요. 어디서든 F8로 FreeHand 창 제어를 중지할 수 있습니다."));
      const state = el("strong");
      state.setAttribute("role", "status");
      const counts = el("p");
      const preview = el("div", "window-preview");
      const picture = el("img");
      picture.alt = t("Target window before the action", "동작 직전의 대상 창");
      const marker = el("span");
      preview.append(picture, marker);
      function clearPreview() {
        preview.hidden = true;
        picture.removeAttribute("src");
      }
      clearPreview();
      const detail = el("pre");
      clearPanel = () => {
        clearPreview();
        detail.textContent = goal.value = "";
        pick.replaceChildren();
      };
      const row = el("div", "row");
      const close = el("button", "btn", t("Close", "닫기"));
      const start = el("button", "btn ink window-start", t("Share window and start", "창 공유 및 시작"));
      const approve = el("button", "btn ink window-approve", t("Allow once", "한 번 허용"));
      const cancel = el("button", "btn danger", t("Stop", "중지"));
      row.append(close, cancel, approve, start);
      const external = el("section", "skydive");
      const open = el("button", "skydive-open", t("Open Skydive in ChatGPT", "ChatGPT 앱에서 Skydive 열기"));
      open.append(icon("external"));
      const warning = el("p", "skydive-info", t(
        "Skydive can see your entire desktop. Use Stop in Skydive. FreeHand’s F8 won’t stop it. " +
          "Enter your goal there. The launch request contains no goal, window or sign-in data.",
        "Skydive는 바탕 화면 전체를 볼 수 있습니다. F8은 적용되지 않으니 Skydive의 중지 버튼을 사용하세요. " +
          "목표는 앱에서 다시 입력하세요. 실행 요청에 목표, 창, 로그인 정보는 포함되지 않습니다."));
      warning.id = "skydive-info";
      open.setAttribute("aria-describedby", warning.id);
      const status = el("p", "skydive-status");
      status.setAttribute("role", "status");
      const resume = el("button", "btn skydive-return", t("Return to FreeHand", "FreeHand로 돌아가기"));
      external.append(open, warning, status, resume);
      const local = el("div", "window-local");
      local.append(engines, info, picker, goal, options, hint, state, counts, preview, detail);
      box.setAttribute("aria-label", launch.title);
      box.append(heading, local, row, external);
      function ready() {
        const handoff = Boolean(opening) || requested;
        box.classList.toggle("skydive-handoff", handoff);
        local.hidden = handoff;
        resume.hidden = !requested;
        start.hidden = active || handoff;
        start.disabled = active || handoff || !pick.value || !goal.value.trim();
        open.disabled = active || handoff || !available;
      }
      function running(value) {
        active = close.hidden = external.hidden = value;
        approve.hidden = true;
        cancel.hidden = !value;
        pick.disabled = goal.disabled = refresh.disabled = value;
        for (const button of engines.children) button.disabled = value;
        for (const input of options.querySelectorAll("input, select")) input.disabled = value;
        ready();
      }
      const unavailable = t("Install or update the ChatGPT app for Windows, then reopen Window control.",
        "Windows용 ChatGPT 앱을 설치하거나 업데이트한 후 창 제어를 다시 여세요.");
      async function checkSkydive() {
        status.textContent = t("Checking for the ChatGPT app…", "ChatGPT 앱 확인 중…");
        try {
          const data = await call("skydive-status");
          if (closed) return;
          available = data.available === true;
          status.textContent = available ? "" : unavailable;
          ready();
        } catch (error) {
          if (!closed) status.textContent = error.message + " " + unavailable;
        }
      }
      async function showRequest() {
        ready();
        status.textContent = t("Requesting ChatGPT from Windows…", "Windows에 ChatGPT 실행 요청 중…");
        try {
          const result = await opening;
          if (closed) return;
          requested = result.requested === true;
          status.textContent = requested
            ? t("Windows accepted the request. Stop Skydive before returning to FreeHand.",
              "Windows가 실행 요청을 받았습니다. Skydive를 중지한 후 FreeHand로 돌아오세요.")
            : unavailable;
        } catch (error) {
          if (!closed) status.textContent = error.message;
        } finally {
          if (!closed) ready();
        }
      }
      open.onclick = () => {
        if (closed || open.disabled || opening) return;
        // Windows receives a launch request only. Never attach the local goal, selection or credentials.
        opening = Promise.resolve().then(() => call("skydive-open")).finally(() => { opening = null; });
        showRequest();
      };
      resume.onclick = () => {
        if (closed || !requested || opening) return;
        requested = false;
        status.textContent = "";
        ready();
        goal.focus();
      };
      function fail(error) {
        if (closed) return;
        stop();
        id = "";
        running(false);
        clearPreview();
        state.textContent = error.message;
        detail.textContent = "";
      }
      async function list() {
        pick.replaceChildren(new Option(t("Choose a window", "대상 창 선택"), ""));
        refresh.disabled = true;
        ready();
        try {
          const data = await call("windows");
          if (closed) return;
          for (const w of data.windows) pick.add(new Option(w.title, w.id));
        } catch (e) { fail(e); }
        finally { refresh.disabled = false; }
      }
      async function display(data) {
        state.textContent = phases[data.state];
        const usage = data.calls ? t("Calls ", "호출 ") + data.calls + "/" + data.max_calls : "";
        counts.textContent = [data.model, usage, t(`${data.inputs} inputs`, `입력 ${data.inputs}회`),
          t(`${data.retries} empty lists`, `빈 목록 ${data.retries}회`)].filter(Boolean).join(" · ");
        const p = data.pending;
        if (p && approval !== p.id) {
          approve.hidden = true;
          clearPreview();
          const s = p.step;
          const action = [s.action, s.text && JSON.stringify(s.text),
            s.x != null && `(${s.x}, ${s.y}) / 1000`, s.dy && `× ${s.dy}`].filter(Boolean);
          detail.textContent = [action.join(" "), p.control,
            s.target && t("Model description — ", "모델 설명 — ") + s.target].filter(Boolean).join("\n");
          const result = await call("preview", { id, approval: p.id });
          if (closed) return;
          picture.src = result.image;
          await picture.decode();
          if (closed) return;
          marker.hidden = !["click", "scroll"].includes(s.action);
          if (!marker.hidden) {
            marker.style.left = s.x / 10 + "%";
            marker.style.top = s.y / 10 + "%";
          }
          preview.hidden = approve.hidden = false;
          window.focus();
        } else if (!p) {
          approve.hidden = true;
          clearPreview();
          detail.textContent = data.message;
        }
        approval = p?.id;
      }
      async function poll() {
        if (closed || !id) return;
        try {
          const data = await call("status", { id });
          if (closed || !id) return;
          if (!reviewing) await display(data);
          if (["completed", "stopped", "error"].includes(data.state)) {
            id = "";
            running(false);
            await list();
            return;
          }
          timer = setTimeout(poll, 450);
        } catch (e) { fail(e); }
      }
      start.onclick = async () => {
        if (closed || start.disabled || opening) return;
        const extra = {};
        if (engine === "terra" && loop.checked) {
          extra.loop = true;
          for (const [key, input] of Object.entries(fields)) {
            if (!input.reportValidity()) return;
            extra[key] = +input.value;
          }
        }
        if (engine === "terra" && +observers.value) extra.observers = +observers.value;
        running(true);
        state.textContent = phases.connecting;
        counts.textContent = detail.textContent = "";
        try {
          const body = { window: pick.value, goal: goal.value };
          if (engine === "terra") body.engine = engine;
          if (Object.keys(extra).length) body.options = extra;
          const data = await call("start", body);
          id = data.id;
          if (closed) stop();
          else poll();
        } catch (e) { fail(e); }
      };
      approve.onclick = async () => {
        if (!approval || !id || reviewing) return;
        reviewing = approve.disabled = true;
        try {
          await call("approve", { id, approval });
          approve.hidden = true;
          clearPreview();
          detail.textContent = "";
          state.textContent = phases.focus;
        } catch (e) { fail(e); }
        finally { reviewing = approve.disabled = false; }
      };
      close.onclick = () => done(null);
      cancel.onclick = () => { if (id) stop(); else done(null); };
      goal.oninput = pick.onchange = ready;
      refresh.onclick = list;
      running(false);
      list();
      if (opening) {
        available = true;
        showRequest();
      } else checkSkydive();
    }, "window-control");
    closed = true;
    clearPanel?.();
    clearTimeout(timer);
    window.removeEventListener("pagehide", stop);
    stop();
  });
})();
