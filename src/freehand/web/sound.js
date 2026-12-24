// Loaded only from the composer button or /sound. This dialog has no dependency on a conversation.
const ko = navigator.language.startsWith("ko");
const t = (en, kr) => ko ? kr : en;
const kinds = {
  effect: t("Effect", "효과음"), ambience: t("Ambience", "환경음"),
  music: t("Music", "음악"), speech: t("Speech", "음성"),
};
const call = (action, body = {}) => api("/api/sound", { action, ...body }, { timeout: 100000 });

function field(label, control) {
  const node = el("label", "task-field", label);
  node.append(control);
  return node;
}

function library(box) {
  const section = el("section", "sound-library");
  const list = el("select", "sound-clips");
  const preview = el("button", "btn sound-preview", t("Preview", "미리 듣기"));
  const save = el("button", "btn sound-save", t("Save WAV", "WAV 저장"));
  const player = el("audio");
  const error = el("p", "sound-error");
  const buttons = el("div", "row");
  buttons.append(preview, save);
  player.controls = true;
  section.hidden = player.hidden = true;
  section.append(field(t("Recent clips on this device", "이 기기의 최근 소리"), list), player, buttons, error);
  box.append(section);
  let current, blob, url;
  function reset() {
    current = blob = null;
    if (url) {
      player.pause();
      player.removeAttribute("src");
      player.load();
      URL.revokeObjectURL(url);
      url = null;
    }
    player.hidden = true;
    preview.disabled = save.disabled = false;
    error.textContent = "";
  }
  async function load(download) {
    const id = list.value;
    if (!/^[0-9a-f]{32}$/.test(id)) return;
    const request = current = {};
    preview.disabled = save.disabled = true;
    error.textContent = "";
    try {
      const wav = blob || await fetchBlob("/api/sound/" + id + ".wav");
      if (request !== current) return;
      blob = wav;
      if (download) saveBlob(blob, "sound-" + id + ".wav");
      else {
        if (!url) player.src = url = URL.createObjectURL(blob);
        player.hidden = false;
        player.focus();
        await player.play();
      }
    } catch (e) {
      if (request === current) error.textContent = e.message;
    } finally {
      if (request === current) preview.disabled = save.disabled = false;
    }
  }
  list.onchange = reset;
  preview.onclick = () => load(false);
  save.onclick = () => load(true);
  function update(clips) {
    if ((clips[0]?.id || "") === (list.options[0]?.value || "")) return;
    reset();
    list.replaceChildren();
    for (const clip of clips) {
      const date = new Date(clip.created * 1000).toLocaleString();
      list.add(new Option([kinds[clip.kind], clip.seconds + "s", date].join(" · "), clip.id));
    }
    section.hidden = !clips.length;
  }
  return { update, reset };
}

export async function openSound(initial) {
  let closed = false, timer, clips;
  await openDialog((box, done) => {
    box.setAttribute("aria-label", "Sound");
    const header = el("div", "sound-header");
    const check = el("button", "btn sound-check", t("Check connection", "연결 확인"));
    const connection = el("p", "sound-connection");
    connection.setAttribute("role", "status");
    header.append(icon("waveform"), el("h2", "", "Sound"), check);
    box.append(header, el("p", "", t(
      "Uses your Codex ChatGPT sign-in and usage. Prompts and audio may be saved in private Sound history. "
      + "Your chat, drafts and attachments stay out of the request.",
      "Codex의 ChatGPT 로그인과 사용량을 이용합니다. 입력한 내용과 소리가 비공개 Sound 기록에 저장될 수 있습니다. "
      + "대화, 작성 중인 메시지, 첨부 파일은 보내지 않습니다.")), connection);
    check.onclick = async () => {
      lookup = true;
      refresh();
      connection.textContent = t("Checking…", "확인 중…");
      try {
        const result = await call("check");
        connection.textContent = result.speech ? t("Sound and speech available.", "소리와 음성을 사용할 수 있습니다.")
          : t("Sound available. No voice catalog.", "소리를 사용할 수 있습니다. 음성 목록은 사용할 수 없습니다.");
      } catch (e) { connection.textContent = e.message; }
      finally { lookup = false; refresh(); }
    };

    const kind = el("select", "sound-kind");
    for (const [id, label] of Object.entries(kinds)) kind.add(new Option(label, id));
    const seconds = Object.assign(el("input", "sound-seconds"), {
      type: "number", required: true, min: 0.1, max: 180, step: 0.1, value: 3,
    });
    const fields = el("div", "task-grid");
    fields.append(field(t("Type", "종류"), kind), field(t("Seconds", "길이(초)"), seconds));
    const text = Object.assign(el("textarea", "sound-prompt"), {
      rows: 3, maxLength: 2000, value: initial, autocomplete: "off",
    });
    const caption = el("span");
    const prompt = el("label", "task-field");
    prompt.append(caption, text);
    const speech = el("div", "sound-speech");
    const search = Object.assign(el("input", "sound-search"), {
      type: "search", autocomplete: "off", placeholder: t("Filter voices", "목소리 검색"),
    });
    search.setAttribute("aria-label", search.placeholder);
    const voice = el("select", "sound-voice");
    const voices = el("button", "btn sound-voices", t("List voices", "목소리 목록 보기"));
    const details = el("p");
    const chooser = field(t("Voice", "목소리"), voice);
    chooser.hidden = search.hidden = true;
    speech.append(voices, search, chooser, details);
    box.append(fields, prompt, speech);
    const status = el("p", "sound-status");
    status.setAttribute("role", "status");
    const close = el("button", "btn sound-close", t("Close", "닫기"));
    const start = el("button", "btn ink sound-start", t("Generate", "생성"));
    const stop = el("button", "btn danger sound-stop", t("Stop waiting", "대기 중지"));
    const row = el("div", "row");
    row.append(close, stop, start);
    box.append(status, row);
    clips = library(box);

    let catalog = [], running = false, pending = false, lookup = false, revision = 0;
    function refresh() {
      const spoken = kind.value === "speech";
      speech.hidden = !spoken;
      caption.textContent = spoken ? t("Script to read verbatim", "그대로 읽을 대사") : t("Description", "소리 설명");
      start.hidden = running;
      stop.hidden = !running;
      stop.disabled = pending;
      check.disabled = voices.disabled = running || pending || lookup;
      start.disabled = running || pending || lookup || !text.value.trim() || text.value.length > 2000
        || !seconds.validity.valid || (spoken && !voice.value);
    }
    function selected() {
      details.textContent = catalog.find(v => v.id === voice.value)?.description || "";
      refresh();
    }
    function filter() {
      const query = search.value.trim().toLowerCase();
      voice.replaceChildren(new Option(t("Choose a voice", "목소리 선택"), ""));
      for (const item of catalog) {
        if ((item.id + " " + item.description).toLowerCase().includes(query)) {
          voice.add(new Option(item.id + " · " + item.description, item.id));
        }
      }
      selected();
    }
    search.oninput = filter;
    voice.onchange = selected;
    voices.onclick = async () => {
      lookup = true;
      refresh();
      details.textContent = t("Loading…", "불러오는 중…");
      try {
        catalog = (await call("voices")).voices;
        if (!catalog.length) throw new Error(t("No voices available.", "사용 가능한 목소리가 없습니다."));
        voices.hidden = true;
        chooser.hidden = search.hidden = false;
        filter();
      } catch (e) { details.textContent = e.message; }
      finally { lookup = false; refresh(); }
    };
    text.oninput = seconds.oninput = kind.onchange = refresh;
    async function request(action, body) {
      clearTimeout(timer);
      const ticket = ++revision;
      pending = action !== "status" || !running;
      refresh();
      try {
        const data = await call(action, body);
        if (closed || ticket !== revision) return;
        running = data.state === "running";
        clips.update(data.clips);
        status.classList.toggle("sound-error", data.state === "error");
        status.textContent = running ? t(
          "Generating… Closing keeps it running. Stop waiting only ends the local wait.",
          "생성 중입니다. 닫아도 계속됩니다. 대기 중지는 이 기기에서의 대기만 종료합니다.") : data.message;
      } catch (e) {
        if (closed || ticket !== revision) return;
        status.classList.add("sound-error");
        status.textContent = e.message;
      }
      if (running) timer = setTimeout(() => request("status"), 1500);
      pending = false;
      refresh();
    }
    start.onclick = () => {
      const body = { kind: kind.value, prompt: text.value, seconds: seconds.valueAsNumber };
      if (kind.value === "speech") body.voice = voice.value;
      request("start", body);
    };
    stop.onclick = () => request("stop");
    close.onclick = () => done(null);
    request("status");
    queueMicrotask(() => text.focus());
  }, "sound");
  closed = true;
  clearTimeout(timer);
  clips.reset();
}
