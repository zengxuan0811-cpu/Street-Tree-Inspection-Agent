const KEY = "fengtai-patrol-workspace-v2";
const ALERT_KEY = "fengtai-patrol-notification-v2";

export default function ({ parentElement, data, setStateValue }) {
  const button = parentElement.querySelector(".patrol-notice-button");
  const status = parentElement.querySelector(".patrol-notice-status");
  if (!button || !status) return;
  parentElement.querySelector(".patrol-notice").hidden = data.showControl === false;
  let available = true;
  try {
    const raw = localStorage.getItem(KEY);
    const packet = raw ? JSON.parse(raw) : null;
    if (packet?.workspace && packet.workspace !== data.workspace) {
      setStateValue("restored", packet);
    } else {
      localStorage.setItem(KEY, JSON.stringify({workspace: data.workspace, records: data.records, profile: data.profile}));
    }
  } catch (error) {
    available = false;
  }

  const compatible = window.isSecureContext && typeof Notification !== "undefined";
  function describe() {
    if (!compatible) status.textContent = "正在使用页面提醒";
    else if (Notification.permission === "granted") status.textContent = "桌面提醒已开启";
    else if (Notification.permission === "denied") status.textContent = "浏览器已关闭桌面通知，页面提醒仍可用";
    else status.textContent = "页面保持打开时可接收提醒";
    if (!available) status.textContent += " · 本浏览器未启用本机备份";
    button.disabled = !compatible || Notification.permission !== "default";
  }

  function notify() {
    if (!compatible || Notification.permission !== "granted" || !data.alert) return;
    try {
      if (localStorage.getItem(ALERT_KEY) === data.alert.id) return;
      const notice = new Notification(data.alert.title, {body: data.alert.message, tag: data.alert.id});
      localStorage.setItem(ALERT_KEY, data.alert.id);
      notice.onclick = () => window.focus();
    } catch (error) {
      // Environments that do not support native notifications still show app alerts.
    }
  }

  async function enable() {
    if (!compatible) return;
    try { await Notification.requestPermission(); } catch (error) { /* Keep the in-app fallback. */ }
    describe();
    notify();
  }

  button.addEventListener("click", enable);
  describe();
  notify();
  return () => button.removeEventListener("click", enable);
}
