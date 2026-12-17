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
  const phases = {
    connecting: t("Connecting to ChatGPT…", "ChatGPT 연결 중…"),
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
      const info = el("p", "", t(
        "Uses the ChatGPT login in Codex CLI. Only the selected window is shared. Avoid private information.",
        "Codex CLI의 ChatGPT 로그인을 사용합니다. 선택한 창 이미지만 전송합니다. 민감한 내용은 가려 주세요."));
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
        "Keep the target in front. Return here to approve uncertain actions. F8 stops control from any window.",
        "대상 창을 앞에 두세요. 확인이 필요한 동작은 이곳에서 승인하세요. 어느 창에서든 F8로 중지할 수 있습니다."));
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
      const start = el("button", "btn ink", t("Share window and start", "창 공유 및 시작"));
      const approve = el("button", "btn ink", t("Allow once", "한 번 허용"));
      const cancel = el("button", "btn danger", t("Stop", "중지"));
      row.append(close, cancel, approve, start);
      box.setAttribute("aria-label", launch.title);
      box.append(heading, info, picker, goal, hint, state, counts, preview, detail, row);
      const ready = () => { start.disabled = !pick.value || !goal.value.trim(); };
      function running(value) {
        start.hidden = close.hidden = value;
        approve.hidden = true;
        cancel.hidden = !value;
        pick.disabled = goal.disabled = refresh.disabled = value;
        ready();
      }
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
        counts.textContent = [data.model, t(`${data.inputs} inputs`, `입력 ${data.inputs}회`),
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
        running(true);
        state.textContent = phases.connecting;
        counts.textContent = detail.textContent = "";
        try {
          const data = await call("start", { window: pick.value, goal: goal.value });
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
    }, "window-control");
    closed = true;
    clearPanel?.();
    clearTimeout(timer);
    window.removeEventListener("pagehide", stop);
    stop();
  });
})();
