// Task controls are bound to the conversation that opened the dialog, even across navigation.
(() => {
  "use strict";
  const t = (en, ko) => navigator.language.startsWith("ko") ? ko : en;
  const launch = $("tasks");
  launch.title = t("Tasks and agents", "작업 관리자");
  launch.setAttribute("aria-label", launch.title);
  launch.append(icon("tasks"));
  addEventListener("freehand-state", () => {
    launch.classList.toggle("supervising", !!view.state?.supervisor);
    launch.title = view.state?.supervisor ? t("Supervisor · 3 saved sessions", "감독 전용 · 하위 대화 3개")
      : t("Tasks and agents", "작업 관리자");
    launch.setAttribute("aria-label", launch.title);
  });
  const path = (sid, action = "jobs") => "/api/sessions/" + encodeURIComponent(sid) + "/" + action;
  const run = (sid, action, fields = {}) => api(path(sid), { action, ...fields });
  async function slots(sid, value) {
    const { state } = await api(path(sid, "config"), { key: "agent_slots", value });
    if (view.session === sid) setState(state);
    return state.busy ? t("Queued for next turn", "다음 작업부터 적용됩니다") : t("Saved", "저장했습니다");
  }
  async function command(text) {
    const [, name, rest] = text.match(/^\/(\w+)\s*([\s\S]*)$/);
    if (!rest || name === "tasks" || (name === "loop" && rest === "status")) {
      await open(name);
      return;
    }
    if (!(await ensureSession())) throw new Error(t("Choose a session.", "대화를 선택하세요."));
    const sid = view.session;
    if (name === "agents") {
      if (!/^([0-3]|supervisor)$/.test(rest)) throw new Error("/agents 0–3 · /agents supervisor");
      toast(await slots(sid, rest === "supervisor" ? rest : Number(rest)));
    } else if (name === "loop" && ["pause", "resume", "stop"].includes(rest)) {
      const data = await run(sid, "status");
      if (!data.cycle || data.cycle.state === "ended") throw new Error(t("No active loop", "실행 중인 루프가 없습니다"));
      await run(sid, rest, { cycle: data.cycle.id });
      toast(t("Loop updated", "루프 상태를 변경했습니다"));
    } else {
      await run(sid, "start", { mode: name, arg: rest });
      toast(t("Started · /tasks for limits and controls", "시작했습니다 · /tasks에서 한도와 진행 상황 확인"));
    }
  }

  function button(text, fn, cls = "") {
    const node = el("button", "btn " + cls, text);
    node.type = "button";
    node.onclick = fn;
    return node;
  }
  async function offer(sid, text) {
    if (view.state?.supervisor || atWork(view.state)) return true;
    const only = /감독\s*(?:만|전용)|supervis(?:e|or)\s*[- ]?only/i.test(text);
    const three = /(?:3|세|three)\s*(?:개(?:의)?\s*)?(?:하위\s*)?(?:세션|대화|sessions)|(?:세션|대화)\s*(?:을\s*)?3개/i;
    if (!only || !three.test(text)) return true;
    const choice = await openDialog((box, done) => {
      box.append(el("h2", "", t("Supervise three sessions?", "하위 대화 3개에 맡길까요?")),
        el("p", "", t("The supervisor only assigns and reviews work. Three saved sessions share this folder. "
          + "This uses more quota and stays on for this conversation until /agents 0.",
          "감독은 분담과 검토만 합니다. 하위 대화 3개는 작업 폴더를 공유하며 사용량이 늘 수 있습니다. "
          + "이 대화에서 /agents 0으로 끌 때까지 유지됩니다.")));
      const row = el("div", "task-line");
      row.append(button(t("Cancel", "취소"), () => done(null)),
        button(t("Keep current mode", "현재 모드로 전송"), () => done("keep")),
        button(t("Supervise and send", "감독 전용으로 전송"), () => done("supervisor"), "ink"));
      box.append(row);
    }, "tasks");
    if (!choice || view.session !== sid || atWork(view.state)) return false;
    if (choice === "supervisor") await slots(sid, choice);
    return view.session === sid && !atWork(view.state) && (choice === "keep" || view.state?.supervisor);
  }
  function field(label, widget) {
    const node = el("label", "task-field", label);
    node.append(widget);
    return node;
  }
  function select(name, entries) {
    const node = el("select", name);
    for (const [id, title] of entries) node.add(new Option(title, id));
    return node;
  }
  function number(key, min, max, value) {
    return Object.assign(el("input", key), { type: "number", min, max, value, required: true });
  }
  async function open(tab = "loop") {
    try {
      if (!(await ensureSession())) return;
      const sid = view.session;
      let closed = false, timer, busy = false, serial = 0;
      const initial = await run(sid, "status");
      if (view.session !== sid) return;
      await openDialog((box, done) => {
        const header = el("div", "task-line");
        header.append(el("h2", "", launch.title), button(t("Close", "닫기"), () => done(null)));
        const status = el("div", "task-feedback");
        status.setAttribute("role", "status");
        const overview = el("div", "task-overview");
        const tabs = el("div", "task-tabs");
        const sections = {};
        function switchTo(id) {
          for (const [key, item] of Object.entries(sections)) {
            item.panel.hidden = id !== key;
            item.btn.setAttribute("aria-pressed", String(id === key));
          }
        }
        function section(key, title) {
          const btn = button(title, () => switchTo(key));
          const panel = el("section", "task-" + key);
          btn.dataset.tab = key;
          sections[key] = { btn, panel };
          tabs.append(btn);
          return panel;
        }
        const schedule = section("loop", t("Loop & goal", "루프와 목표"));
        const agents = section("agents", t("Agents", "에이전트"));
        const mail = section("mail", t("Session mail", "세션 통신"));
        switchTo(tab === "agents" ? "agents" : "loop");
        box.setAttribute("aria-label", launch.title);
        box.append(header, el("p", "task-id", (view.state?.title || sid) + " · " + initial.model),
          overview, tabs, schedule, agents, mail, status);
        async function action(fn) {
          if (closed || busy) return;
          busy = true;
          serial++;
          status.textContent = "";
          try {
            const message = await fn();
            if (typeof message === "string") status.textContent = message;
            if (!closed) draw(await run(sid, "status"));
          } catch (e) { status.textContent = e.message; }
          finally { busy = false; }
        }
        const act = (label, op, body, cls) => button(label, () => action(() => run(sid, op, body)), cls);
        const mode = select("task-mode", [["loop", t("Repeat", "주기적 반복")], ["goal", t("Verify goal", "목표 검증")]]);
        const prompt = el("textarea", "task-prompt");
        prompt.maxLength = 6000;
        prompt.rows = 3;
        const fields = el("div", "task-grid");
        const interval = number("task-interval", 5, 43200, 300);
        const rounds = number("task-rounds", 1, 100, 6);
        const mins = number("task-minutes", 1, 1440, 60);
        const calls = number("task-calls", 1, 500, 60);
        const tokens = number("task-tokens", 0, 10000000, 0);
        const repeat = field(t("Interval (sec)", "간격(초)"), interval);
        fields.append(repeat, field(t("Iterations", "최대 횟수"), rounds),
          field(t("Minutes", "시간 한도(분)"), mins), field(t("Model calls", "전체 호출 한도"), calls),
          field(t("Tokens (0 = no cap)", "토큰 한도(0은 제한 없음)"), tokens));
        const recover = Object.assign(el("input", "task-recover"), { type: "checkbox" });
        const restore = el("label", "task-tick");
        restore.append(recover, t("Resume scheduled waits after server restart", "서비스 재시작 후 대기 중인 예약 복구"));
        mode.onchange = () => {
          const goal = mode.value === "goal";
          restore.hidden = repeat.hidden = goal;
          rounds.min = goal ? 2 : 1;
          prompt.placeholder = goal ? t("Goal and how to verify it", "목표와 완료 확인 방법")
            : t("What should run now and then repeat?", "지금 시작하고 반복할 작업");
        };
        mode.value = tab === "goal" ? "goal" : "loop";
        mode.onchange();
        const start = button(t("Start now", "지금 시작"), () => action(async () => {
          for (const input of fields.querySelectorAll("input")) {
            if (input.offsetWidth && !input.reportValidity()) return;
          }
          await run(sid, "start", { mode: mode.value, text: prompt.value, interval: +interval.value,
            rounds: +rounds.value, minutes: +mins.value, calls: +calls.value, tokens: +tokens.value,
            recover: recover.checked });
          prompt.value = "";
        }), "ink task-start");
        schedule.append(mode, prompt, fields, restore, el("p", "", t(
          "Runs in this session even with this tab closed. All agents share the call limit.",
          "탭을 닫아도 이 세션에서 계속 실행됩니다. 하위 에이전트 호출도 한도에 포함됩니다.")), start);
        const count = select("task-slots", [0, 1, 2, 3].map(n => [n, n || t("Off", "끄기")]));
        count.add(new Option(t("Supervisor · 3 saved sessions", "감독 전용 · 하위 대화 3개"), "supervisor"));
        count.value = initial.supervisor ? "supervisor" : initial.slots;
        const settings = el("div", "task-line");
        settings.append(field(t("Delegation", "작업 분담"), count),
          button(t("Apply", "적용"), () => action(() =>
            slots(sid, count.value === "supervisor" ? count.value : +count.value)), "ink task-save"));
        const workers = el("div", "task-workers");
        agents.append(settings, el("p", "", t(
          "Numbers allow temporary workers. Supervisor assigns each turn to the same three saved conversations "
          + "and cannot run commands itself.",
          "숫자는 임시 에이전트 수입니다. 감독 전용은 매번 같은 하위 대화 3개에 작업을 맡기고 직접 명령을 실행하지 않습니다.")),
          el("p", "", t(
          "Applies to this session, including Persistent. Workers share the project. More agents can use more quota.",
          "Persistent와 함께 사용할 수 있습니다. 이 대화에만 적용되며 작업 폴더를 공유하고 사용량이 늘 수 있습니다.")),
          workers);
        const peer = select("task-peer", [["", t("Choose a session", "상대 세션 선택")]]);
        const auto = Object.assign(el("input", "task-auto"), { type: "checkbox" });
        const accept = el("label", "task-tick");
        accept.append(auto, t("Deliver automatically both ways", "양방향 자동 전달"));
        const links = el("div", "task-links");
        const target = select("task-target", []);
        const message = el("textarea", "task-note");
        message.placeholder = t("Note to the linked session", "연결한 세션으로 보낼 메시지");
        message.maxLength = 2000;
        const send = button(t("Send note", "보내기"), () => action(async () => {
          await run(sid, "send", { peer: target.value, message: message.value });
          message.value = "";
          return t("Sent", "전송했습니다");
        }), "task-send");
        const notes = el("div", "task-notes");
        const names = new Map();
        let linkKey, noteKey;
        mail.append(peer, accept, button(t("Link sessions", "세션 연결"),
          () => action(() => run(sid, "link", { peer: peer.value, auto: auto.checked })), "task-link"),
          el("p", "", t("Only notes are shared. Delivered notes appear on the next model call. Links end on restart.",
            "메시지만 공유하며 다음 모델 호출에 전달됩니다. 서비스 재시작 시 연결이 해제됩니다.")),
          links, target, message, send, notes);
        function drawMail(d) {
          if (linkKey !== JSON.stringify(d.links)) {
            linkKey = JSON.stringify(d.links);
            const selected = target.value;
            links.replaceChildren();
            target.replaceChildren();
            for (const [id, direct] of Object.entries(d.links)) {
              const line = el("div", "task-line");
              const title = names.get(id) || id;
              line.append(el("span", "", title + (direct ? t(" · Auto", " · 자동") : t(" · Review", " · 승인"))),
                act(t("Unlink", "연결 해제"), "unlink", { peer: id }));
              links.append(line);
              target.add(new Option(title, id));
            }
            if (d.links[selected] !== undefined) target.value = selected;
            target.hidden = message.hidden = send.hidden = !target.options.length;
          }
          const key = JSON.stringify(d.messages);
          if (noteKey === key) return;
          noteKey = key;
          notes.replaceChildren();
          for (const m of d.messages.slice().reverse()) {
            const note = el("div", "task-message");
            const incoming = m.to === sid;
            const id = incoming ? m.from : m.to;
            note.append(el("small", "", (incoming ? "← " : "→ ") + (names.get(id) || id)
              + (m.ready ? t(" · Delivered", " · 전달됨") : t(" · Pending", " · 승인 대기"))),
              el("div", "", m.text));
            if (incoming && !m.ready) note.append(act(t("Accept", "승인"), "accept", { id: m.id }),
              act(t("Reject", "거절"), "reject", { id: m.id }));
            notes.append(note);
          }
        }
        function draw(d) {
          if (closed) return;
          const j = d.cycle;
          overview.replaceChildren();
          start.disabled = d.busy;
          const pause = t("Pause", "일시정지"), resume = t("Resume", "재개"), stop = t("Stop", "중지");
          if (j && (j.state !== "ended" || !d.busy)) {
            const label = { waiting: t("Waiting", "대기"), paused: t("Paused", "일시정지"),
              working: t("Working", "진행 중"), ended: t("Ended", "종료") };
            let text = (label[j.state] || j.state) + " · " + j.round + "/" + j.rounds
              + t(" runs · ", "회 · 호출 ") + j.calls + "/" + j.maximum;
            text += " · " + j.tokens + (j.token_limit ? "/" + j.token_limit : "") + t(" tokens", " 토큰");
            if (j.state === "waiting") text += " · " + new Date(j.wake * 1000).toLocaleTimeString();
            overview.append(el("strong", "", text));
            if (j.reason) overview.append(el("div", "", j.reason));
          }
          if (d.busy) {
            const scope = j && j.state !== "ended" ? { cycle: j.id } : {};
            if (scope.cycle) overview.append(j.state === "paused"
              ? act(resume, "resume", scope) : act(pause, "pause", scope));
            overview.append(act(stop, "stop", scope, "danger task-stop"));
          }
          workers.replaceChildren(el("p", "", t("Session calls · ", "세션 누적 호출 · ") + d.calls
            + t(" · Output tokens ", " · 출력 토큰 ") + d.tokens));
          for (const worker of d.workers) {
            const row = el("div", "task-line");
            const name = worker.name;
            const title = worker.title || names.get(worker.session) || name;
            row.append(el("span", "", title + " · " + worker.state + " · " + worker.calls + t(" calls", "회")
              + " · " + worker.tokens + t(" tokens", " 토큰")));
            if (worker.session) row.append(button(t("Open", "대화 열기"), () => {
              done(null);
              openSession(worker.session).catch(missing);
            }, "task-open"));
            const target = { name, worker: worker.id };
            if (worker.state === "running") {
              row.append(worker.paused ? act(resume, "worker", { ...target, op: "resume" })
                : act(pause, "worker", { ...target, op: "pause" }),
              act(stop, "worker", { ...target, op: "stop" }, "danger"));
            }
            workers.append(row);
          }
          for (const other of d.running) {
            workers.append(button("↗ " + (names.get(other.id) || other.id), () => {
              done(null);
              openSession(other.id);
            }));
          }
          drawMail(d);
        }
        draw(initial);
        run(sid, "choices").then(data => {
          if (closed) return;
          for (const item of data.sessions) {
            const title = item.title === item.id ? item.id : item.title + " · " + item.id.slice(-6);
            names.set(item.id, title);
            peer.add(new Option(title, item.id));
          }
          noteKey = linkKey = null;
        }).catch(e => { status.textContent = e.message; });
        async function poll() {
          if (closed) return;
          const version = serial;
          try {
            const data = await run(sid, "status");
            if (!busy && serial === version) draw(data);
          } catch (e) { status.textContent = e.message; }
          if (!closed) timer = setTimeout(poll, 1400);
        }
        timer = setTimeout(poll, 800);
      }, "tasks");
      closed = true;
      clearTimeout(timer);
    } catch (e) { notice(e.message); }
  }
  launch.onclick = () => open();
  window.freehandTasks = { command, open, offer };
})();
