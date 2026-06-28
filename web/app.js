let sessionId = null;
const log = document.getElementById("log");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const tasksEl = document.getElementById("tasks");

async function ensureSession() {
  if (sessionId) return sessionId;
  const r = await fetch("/sessions", { method: "POST" });
  const data = await r.json();
  sessionId = data.session_id;
  return sessionId;
}

function addMsg(cls, text) {
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.textContent = text;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

async function sendMessage() {
  const content = input.value.trim();
  if (!content) return;
  input.value = "";
  try {
    addMsg("user", content);
    const sid = await ensureSession();
    // Use fetch + ReadableStream to consume the SSE response.
    const resp = await fetch(`/sessions/${sid}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    });
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf("\n\n")) !== -1) {
        const chunk = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        const line = chunk.split("\n").find(l => l.startsWith("data:"));
        if (!line) continue;
        const evt = JSON.parse(line.slice(5).trim());
        if (evt.type === "assistant") {
          if (evt.data.text) addMsg("assistant", evt.data.text);
          for (const tc of evt.data.tool_calls || [])
            addMsg("tool", `→ ${tc.name}(${JSON.stringify(tc.input)})`);
        } else if (evt.type === "tool_results") {
          for (const r of evt.data.results)
            addMsg("tool", `← ${r.content}`);
        }
      }
    }
  } catch (e) {
    addMsg("assistant", "[error] " + (e && e.message ? e.message : e));
  } finally {
    refreshTasks();
  }
}

async function refreshTasks() {
  try {
    const r = await fetch("/tasks");
    const data = await r.json();
    tasksEl.innerHTML = "";
    if (!data.tasks.length) { tasksEl.textContent = "(no tasks)"; return; }
    for (const t of data.tasks) {
      const div = document.createElement("div");
      div.className = "task";
      div.textContent = `[${t.status}] ${t.subject}` + (t.owner ? ` (@${t.owner})` : "");
      tasksEl.appendChild(div);
    }
  } catch (e) {
    tasksEl.textContent = "(failed to load tasks)";
  }
}

sendBtn.addEventListener("click", sendMessage);
input.addEventListener("keydown", e => { if (e.key === "Enter") sendMessage(); });
refreshTasks();