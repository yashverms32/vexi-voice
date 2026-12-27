const $ = id => document.getElementById(id);
const talk = $("talk"), status = $("status"), question = $("question");
let socket, ready = false, reconnectTimer, backoff = 500;
let turn = 0, state = "idle", pending = false, confirmationInFlight = false;
let conversation = null, lastUse = 0, warning = "", micMessage = "";
let context, stream, capture, micSource, silent, hiddenTimer, guardTimer, hiddenAt = 0;
let sources = new Set(), nextTime = 0, decode = Promise.resolve(), chunkIndex = 0, lastChunk = false;
let listenKind = "direct", micRequested = false;
let cancelled = 0;

function render(message = "") {
  // "starting" is for show only: connecting, or waiting for the microphone.
  const look = state === "idle" && (micRequested || (!ready && $("reload").hidden)) ? "starting" : state;
  $("app").dataset.state = look;
  $("app").dataset.confirm = pending;
  $("live").textContent = state === "idle" ? "Standby" : "Live";
  $("label").textContent = {idle: "Tap to talk", starting: "Starting", listening: "Listening",
    thinking: "Thinking", speaking: "Stop"}[look];
  talk.setAttribute("aria-label", {idle: "Start talking to Vexi", starting: "Starting",
    listening: "Stop listening", thinking: "Stop Vexi", speaking: "Stop Vexi speaking"}[look]);
  talk.disabled = !ready;
  $("send").disabled = !ready || !question.value.trim();
  $("confirmation").hidden = !pending;
  status.textContent = warning || message || micMessage || (ready ? "Ready" : "Connecting...");
  if (state !== "listening") $("app").style.removeProperty("--level");
}

// Replaces a line of the conversation and lets it slide in.
function show(id, text) {
  const line = $(id);
  line.textContent = text;
  line.classList.remove("new");
  void line.offsetWidth;
  line.classList.add("new");
}

function typing(open) {
  $("form").hidden = !open;
  $("type").hidden = open;
}

function send(type, fields = {}) {
  if (ready && socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({type, ...fields}));
    return true;
  }
  return false;
}

function captureTurn(number) {
  capture?.port.postMessage(number);
  stream?.getAudioTracks().forEach(track => { track.enabled = Boolean(number); });
}

function stopPlayback() {
  clearTimeout(guardTimer);
  for (const source of sources) {
    try { source.stop(); } catch {}
  }
  sources.clear();
  nextTime = 0;
  decode = Promise.resolve();
  chunkIndex = 0;
  lastChunk = false;
}

function clearTurn() {
  captureTurn(0);
  stopPlayback();
  state = "idle";
}

function cancel() {
  if (state !== "idle" || pending) {
    cancelled = turn;
    send("cancel", {turn});
  }
  clearTurn();
  pending = false;
  render();
}

async function audioFromTap() {
  if (navigator.audioSession) {
    try { navigator.audioSession.type = "play-and-record"; } catch {}
  }
  if (!context || context.state === "closed") {
    context = new AudioContext();
    context.addEventListener("statechange", () => {
      if (context.state === "interrupted" && state === "listening") {
        cancel();
        micMessage = "Audio was interrupted. Tap to listen again.";
        render();
      }
      if (context.state === "interrupted" && state === "speaking") {
        cancel();
        render("Audio was interrupted. You can read the answer.");
      }
    });
  }
  return context.resume();
}

function releaseMic() {
  captureTurn(0);
  micSource?.disconnect();
  capture?.disconnect();
  silent?.disconnect();
  for (const track of stream?.getTracks() || []) track.stop();
  stream = capture = micSource = silent = null;
}

async function openMic() {
  if (stream?.getAudioTracks().some(track => track.readyState === "live")) return true;
  releaseMic();
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: {
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true
    }});
    for (const track of stream.getAudioTracks()) {
      track.enabled = false;
      track.addEventListener("ended", () => {
        releaseMic();
        if (state === "listening") cancel();
        micMessage = "Tap to reopen the microphone.";
        render();
      }, {once: true});
    }
    await context.audioWorklet.addModule("/capture.js");
    capture = new AudioWorkletNode(context, "capture");
    micSource = context.createMediaStreamSource(stream);
    micSource.connect(capture);
    silent = context.createGain();
    silent.gain.value = 0;
    capture.connect(silent).connect(context.destination);
    capture.port.onmessage = ({data}) => {
      if (data.turn !== turn || state !== "listening" || !ready) return;
      if (socket.bufferedAmount > 65536) {
        cancel();
        warning = "The connection is too slow. Try again.";
        render();
        return;
      }
      const packet = new ArrayBuffer(1028);
      const view = new DataView(packet);
      view.setUint32(0, turn);
      let energy = 0;
      data.frame.forEach((sample, index) => {
        view.setInt16(4 + index * 2, sample, true);
        energy += (sample / 32768) ** 2;
      });
      socket.send(packet);
      $("app").style.setProperty("--level", Math.min(1, Math.sqrt(energy / 512) * 6));
    };
    micMessage = "";
    return true;
  } catch {
    releaseMic();
    micMessage = "Microphone unavailable. Allow microphone access or type your question.";
    typing(true);
    render();
    return false;
  }
}

function start(kind) {
  if (!ready || !stream || context?.state !== "running" || document.hidden) return;
  stopPlayback();
  warning = "";
  turn++;
  listenKind = kind;
  state = "listening";
  send("listen", {turn, kind});
  captureTurn(turn);
  render(kind === "confirmation" ? "Say yes or no" : "Listening...");
}

talk.addEventListener("click", async () => {
  if (state !== "idle") { cancel(); return; }
  if (micRequested) return;
  micRequested = true;
  render("Starting up...");
  try {
    const audio = audioFromTap();
    const mic = openMic();
    await audio;
    const opened = await mic;
    micRequested = false;
    if (opened) start(pending ? "confirmation" : "direct");
  } catch {
    micMessage = "Audio is unavailable. You can still type.";
    render();
  } finally {
    micRequested = false;
    render(status.textContent === "Starting up..." ? "" : status.textContent);
  }
});

function typed(text) {
  if (!ready || !text.trim()) return false;
  // A typed confirmation replaces confirmation listening without cancelling the request.
  if (!pending && state !== "idle") cancel();
  clearTurn();
  warning = "";
  confirmationInFlight = pending;
  pending = false;
  turn++;
  state = "thinking";
  listenKind = "direct";
  const sent = send("text", {turn, text: text.trim()});
  render("Thinking...");
  return sent;
}

$("type").addEventListener("click", () => {
  typing(true);
  question.focus();
});
$("close").addEventListener("click", () => typing(false));
question.addEventListener("input", () => { $("send").disabled = !ready || !question.value.trim(); });
$("form").addEventListener("submit", event => {
  event.preventDefault();
  audioFromTap().catch(() => {});
  if (typed(question.value)) {
    question.value = "";
    $("send").disabled = true;
  }
});
for (const value of ["yes", "no"]) {
  $(value).addEventListener("click", () => {
    audioFromTap().catch(() => {});
    typed(value);
  });
}

function play(buffer, number) {
  if (buffer.byteLength < 53 || buffer.byteLength > 4 * 1024 * 1024 + 9) {
    socket.close(4008);
    return;
  }
  const view = new DataView(buffer);
  if (view.getUint32(0) < number) return;
  if (view.getUint32(0) !== number || view.getUint32(4) !== chunkIndex || lastChunk ||
      view.getUint8(8) > 1 || view.getUint32(9) !== 0x52494646) {
    socket.close(4008);
    return;
  }
  chunkIndex++;
  lastChunk = view.getUint8(8) === 1;
  decode = decode.then(async () => {
    if (number !== turn || state !== "speaking" || !context) return;
    const audio = await context.decodeAudioData(buffer.slice(9));
    if (number !== turn || state !== "speaking" || context.state !== "running") return;
    const source = context.createBufferSource();
    source.buffer = audio;
    source.connect(context.destination);
    const time = Math.max(context.currentTime + 0.015, nextTime);
    nextTime = time + audio.duration;
    sources.add(source);
    source.onended = () => sources.delete(source);
    source.start(time);
  }).catch(() => {
    if (number === turn) { cancel(); render("Audio playback failed. You can read the answer."); }
  });
}

function afterPlayback(number) {
  decode.then(() => {
    if (number !== turn || state !== "speaking") return;
    const finish = () => {
      if (number !== turn || state !== "speaking") return;
      if (context?.state === "running" && sources.size) {
        guardTimer = setTimeout(finish, 50);
        return;
      }
      state = "idle";
      render(pending ? "Choose yes or no" : "");
      if (stream && context?.state === "running" && !document.hidden) {
        guardTimer = setTimeout(() => {
          if (number === turn && state === "idle") start(pending ? "confirmation" : "followup");
        }, 200);
      }
    };
    finish();
  });
}

function receive(event) {
  if (typeof event.data !== "string") {
    if (state === "speaking") play(event.data, turn);
    return;
  }
  let data;
  try {
    if (new TextEncoder().encode(event.data).length > 16384) throw Error();
    data = JSON.parse(event.data);
    if (!validMessage(data)) throw Error();
  } catch {
    socket.close(4008);
    return;
  }
  if (data.type === "ready") {
    ready = true;
    backoff = 500;
    if (warning === "Connection lost.") {
      warning = "";
      $("reload").hidden = true;
    }
    render();
    return;
  }
  if (data.type === "notice") {
    warning = data.message;
    confirmationInFlight = false;
    render();
    return;
  }
  if (data.turn !== turn) return;
  if (data.turn === cancelled && !(data.type === "idle" && data.reason === "cancelled")) return;
  if (data.type === "listening") {
    render(listenKind === "confirmation" ? "Say yes or no" : "Listening...");
  } else if (data.type === "thinking") {
    captureTurn(0);
    state = "thinking";
    render("Thinking...");
  } else if (data.type === "heard") {
    captureTurn(0);
    if (pending) confirmationInFlight = true;
    pending = false;
    show("heard", data.text);
    $("reply").textContent = "";
    state = "thinking";
    render("Thinking...");
  } else if (data.type === "reply") {
    conversation = data.conversation;
    lastUse = Date.now();
    confirmationInFlight = false;
    pending = data.needsYes;
    show("reply", data.text);
    state = "speaking";
    render(pending ? "Confirmation required" : "Speaking...");
    $("conversation").scrollTop = pending ? $("conversation").scrollHeight : 0;
  } else if (data.type === "done") {
    if (chunkIndex && !lastChunk) {
      socket.close(4008);
      return;
    }
    afterPlayback(turn);
  } else if (data.type === "idle" || data.type === "error") {
    const unanswered = pending && data.reason === "silence";
    clearTurn();
    pending = false;
    confirmationInFlight = false;
    conversation = data.conversation || null;
    if (data.uncertain) warning = "The confirmation may have gone through. Check before trying again.";
    render(data.message || (unanswered ? "No answer, so nothing was sent." : ""));
  }
}

function validMessage(data) {
  if (!data || typeof data !== "object" || Array.isArray(data)) return false;
  const text = value => typeof value === "string";
  const bool = value => typeof value === "boolean";
  const id = value => value === null || (text(value) && /^[a-zA-Z0-9_-]{1,128}$/.test(value));
  const keys = (...names) => Object.keys(data).length === names.length &&
    names.every(name => Object.hasOwn(data, name));
  if (data.type === "ready") return keys("type");
  if (data.type === "notice") return keys("type", "message", "uncertain") &&
    text(data.message) && bool(data.uncertain);
  if (!Number.isInteger(data.turn) || data.turn < 1 || data.turn > 0xffffffff) return false;
  const turnKeys = (...names) => keys("type", "turn", ...names);
  switch (data.type) {
    case "listening":
      return turnKeys("kind") && ["direct", "followup", "confirmation"].includes(data.kind);
    case "thinking":
    case "done":
      return turnKeys();
    case "heard":
      return turnKeys("text") && text(data.text);
    case "reply":
      return turnKeys("text", "needsYes", "conversation") && text(data.text) && bool(data.needsYes) &&
        id(data.conversation) && (!data.needsYes || data.conversation !== null);
    case "idle":
      return (turnKeys("reason", "conversation") ||
        (turnKeys("reason", "conversation", "uncertain") && bool(data.uncertain))) &&
        text(data.reason) && id(data.conversation);
    case "error":
      return turnKeys("message", "uncertain") && text(data.message) && bool(data.uncertain);
    default:
      return false;
  }
}

async function disconnected(code) {
  ready = false;
  clearTurn();
  pending = false;
  conversation = null;
  const uncertain = confirmationInFlight;
  confirmationInFlight = false;
  warning = uncertain ? "The confirmation may have gone through. Check before trying again."
    : code === 4401 ? "Your sign-in expired. Reload to sign in again." : "Connection lost.";
  $("reload").hidden = false;
  render();
  if (code === 4401 && !uncertain) return;
  if (!uncertain) {
    try {
      const response = await fetch("/session", {headers: {"X-Requested-With": "XMLHttpRequest"}, redirect: "manual", cache: "no-store"});
      if (code === 4401 || response.type === "opaqueredirect" || [401, 403].includes(response.status)) {
        warning = "Your sign-in expired. Reload to sign in again.";
        render();
        return;
      }
    } catch {}
  }
  if (!document.hidden) {
    reconnectTimer = setTimeout(connect, backoff);
    backoff = Math.min(backoff * 2, 15000);
  }
}

function connect() {
  if (document.hidden || socket?.readyState === WebSocket.OPEN || socket?.readyState === WebSocket.CONNECTING) return;
  socket = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  socket.binaryType = "arraybuffer";
  socket.onopen = () => {
    if (Date.now() - lastUse >= 900000) conversation = null;
    socket.send(JSON.stringify({type: "hello", ...(conversation ? {conversation} : {})}));
  };
  socket.onmessage = receive;
  socket.onclose = event => disconnected(event.code);
}

$("reload").addEventListener("click", () => location.reload());
document.addEventListener("visibilitychange", () => {
  clearTimeout(hiddenTimer);
  clearTimeout(reconnectTimer);
  if (document.hidden) {
    cancel();
    hiddenAt = Date.now();
    hiddenTimer = setTimeout(releaseMic, 60000);
  } else {
    if (hiddenAt && Date.now() - hiddenAt >= 60000) releaseMic();
    connect();
    render();
  }
});
setInterval(() => {
  if (Date.now() - lastUse >= 900000 && !pending) conversation = null;
}, 30000);
connect();
