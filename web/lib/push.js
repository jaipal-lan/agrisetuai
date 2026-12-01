// Web-Push client helpers: feature-detect, read state, subscribe/unsubscribe.
// The backend is gated on VAPID keys; getState() reports enabled=false when the
// server has no keys so the UI can explain why the toggle is unavailable.
import { api } from "./api";

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const arr = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i += 1) arr[i] = raw.charCodeAt(i);
  return arr;
}

export function pushSupported() {
  return (
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window
  );
}

// { supported, enabled (server configured), subscribed }
export async function getPushState() {
  if (!pushSupported()) return { supported: false, enabled: false, subscribed: false };
  let vk;
  try {
    vk = await api("/push/vapid-key");
  } catch (e) {
    return { supported: true, enabled: false, subscribed: false };
  }
  let subscribed = false;
  try {
    const reg = await navigator.serviceWorker.getRegistration();
    const sub = reg && (await reg.pushManager.getSubscription());
    subscribed = !!sub;
  } catch (e) {
    /* ignore */
  }
  return { supported: true, enabled: !!vk.enabled, key: vk.key, subscribed };
}

export async function enablePush() {
  if (!pushSupported()) throw new Error("unsupported");
  const vk = await api("/push/vapid-key");
  if (!vk.enabled || !vk.key) throw new Error("not_configured");
  const perm = await Notification.requestPermission();
  if (perm !== "granted") throw new Error("denied");
  const reg = await navigator.serviceWorker.register("/sw.js");
  await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: urlBase64ToUint8Array(vk.key),
  });
  const j = sub.toJSON();
  await api("/push/subscribe", {
    method: "POST",
    body: {
      endpoint: sub.endpoint,
      keys: { p256dh: j.keys.p256dh, auth: j.keys.auth },
      ua: navigator.userAgent,
    },
  });
  return true;
}

export async function disablePush() {
  const reg = await navigator.serviceWorker.getRegistration();
  if (!reg) return;
  const sub = await reg.pushManager.getSubscription();
  if (sub) {
    try {
      await api("/push/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } });
    } catch (e) {
      /* best-effort server cleanup */
    }
    await sub.unsubscribe();
  }
}
