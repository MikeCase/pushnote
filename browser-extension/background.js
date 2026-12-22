const BRIDGE_URL = "http://127.0.0.1:3947/tab";
const BRIDGE_HEADER = "X-Pushnote-Bridge";

async function report() {
  try {
    const tabs = await chrome.tabs.query({
      active: true,
      lastFocusedWindow: true,
    });
    const tab = tabs && tabs[0];
    if (!tab || typeof tab.url !== "string") return;
    if (!/^https?:\/\//i.test(tab.url)) return;
    await fetch(BRIDGE_URL, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        [BRIDGE_HEADER]: "1",
      },
      body: JSON.stringify({ url: tab.url, title: tab.title || "" }),
    });
  } catch (e) {
    // Pushnote may not be running, or the bridge may be disabled.
  }
}

function scheduleReport() {
  try {
    report();
  } catch (e) {
    // Never let reporting break the service worker.
  }
}

chrome.tabs.onActivated.addListener(scheduleReport);
chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (
    tab &&
    tab.active &&
    (changeInfo.url || changeInfo.title || changeInfo.status === "complete")
  ) {
    scheduleReport();
  }
});
chrome.windows.onFocusChanged.addListener((windowId) => {
  if (windowId !== chrome.windows.WINDOW_ID_NONE) scheduleReport();
});
chrome.runtime.onStartup.addListener(scheduleReport);
chrome.runtime.onInstalled.addListener(() => {
  try {
    chrome.alarms.create("pushnote-tab", { periodInMinutes: 1 });
  } catch (e) {
    // alarms may be unavailable in unusual contexts.
  }
  scheduleReport();
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm && alarm.name === "pushnote-tab") scheduleReport();
});

try {
  chrome.alarms.create("pushnote-tab", { periodInMinutes: 1 });
} catch (e) {
  // ignore
}
scheduleReport();
