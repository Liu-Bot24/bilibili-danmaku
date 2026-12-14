/* Optional P1 observation only. No API keys, prompt text or result bodies. */
(() => {
  "use strict";
  for (const button of document.querySelectorAll?.("[data-analytics-privacy]") || []) {
    button.addEventListener("click",()=>{
      const off=button.dataset.analyticsPrivacy==="off";
      document.cookie="analytics_p1_optout="+(off?"1":"0")+"; Path=/; Max-Age="+(off?31536000:0)+"; SameSite=Lax; Secure";
      window.location.reload();
    });
  }
  const optedOut=window.navigator?.globalPrivacyControl===true || window.navigator?.doNotTrack==="1" || /(?:^|;\s*)analytics_p1_optout=1(?:;|$)/.test(document.cookie || "");
  const enabled = !optedOut && document.currentScript?.dataset.enabled === "1" && typeof window.crypto?.getRandomValues === "function";
  for (const status of document.querySelectorAll?.("[data-analytics-privacy-status]") || []) {
    status.textContent=document.documentElement?.lang?.startsWith("en")?(enabled?"Extended usage reporting is on.":"Extended usage reporting is off."):(enabled?"新增使用统计已开启。":"新增使用统计已关闭。");
  }
  let attempt = "";
  let analysis = "";
  const seen = new WeakMap();
  const subscriptions = new WeakMap();
  const counters = {sent:0,failed:0,dropped:0};
  let active = 0;
  const uuid = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,"0")).join("");
  async function send(eventName, taskId, analysisId, extra={}) {
    if (!enabled || (!taskId && !analysisId)) return;
    if (active >= 4) { counters.dropped++; return; }
    let eventId;try {eventId=uuid();} catch (_) {counters.dropped++;return;}
    const payload = {event_id:eventId,event_name:eventName,task_id:taskId || "",analysis_id:analysisId || "",...extra};
    const body = JSON.stringify(payload);
    active++;
    try {
      for (let retry=0; retry<2; retry++) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(),2000);
        try {
          const response = await fetch("/api/v2/analytics-events",{
            method:"POST",headers:{"Content-Type":"application/json"},body,
            credentials:"same-origin",keepalive:true,signal:controller.signal
          });
          if (response.ok) { counters.sent++; return; }
          if (response.status<500 && response.status!==429) break;
        } catch (_) { /* Failure is counted; the website flow stays usable. */ }
        finally { clearTimeout(timeout); }
      }
      counters.failed++;
    } finally { active--; }
  }
  function observeResult(element, taskId, analysisId) {
    if (!enabled || !element || (!taskId && !analysisId)) return;
    if (typeof IntersectionObserver !== "function") {counters.dropped++;return;}
    subscriptions.get(element)?.();
    analysis = analysisId || analysis;
    element.dataset.analyticsTask = taskId || "";
    element.dataset.analyticsAnalysis = analysisId || "";
    const signature = (taskId || "") + ":" + (analysisId || "");
    if (seen.get(element) === signature) return;
    const visible = () => {
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return document.visibilityState === "visible" && style.display !== "none" &&
        style.visibility !== "hidden" && rect.width > 0 &&
        Math.min(rect.bottom,innerHeight)-Math.max(rect.top,0) >= 40;
    };
    let observer;
    const cleanup = () => {observer?.disconnect();document.removeEventListener("visibilitychange",check);};
    const check = () => {
      if ((element.dataset.analyticsTask + ":" + element.dataset.analyticsAnalysis) !== signature) {cleanup();return;}
      if (!visible() || seen.get(element) === signature) return;
      seen.set(element,signature);
      send("result_presented",taskId,analysisId);
      cleanup();
    };
    observer = new IntersectionObserver(check,{threshold:[0,0.01,0.25]});
    observer.observe(element);
    subscriptions.set(element,cleanup);
    document.addEventListener("visibilitychange",check);
    // Bound observers even if an element is removed or never becomes visible.
    setTimeout(cleanup,600000);
    requestAnimationFrame(check);
  }
  if (enabled) document.addEventListener("click", event => {
    const target = event.target.closest?.("[data-ops-event]");
    if (!target || target.disabled || target.getAttribute?.("aria-disabled")==="true") return;
    const action=target.dataset.opsEvent;
    const exporting=["csv_download_click","txt_download_click"].includes(action);
    const engaging=["share_report_click","share_copy_link_click","share_card_download_click"].includes(action);
    if (!exporting && !engaging) return;
    const container = target.closest("[data-analytics-analysis]");
    if (engaging && !container) return;
    send(exporting?"export_clicked":"result_engaged",container?.dataset.analyticsTask || "",container?.dataset.analyticsAnalysis || analysis,engaging?{result_action:action}:{});
  },true);
  window.AnalyticsP1 = {
    enabled,
    newAttempt() { try {if (enabled) attempt=uuid();} catch (_) {counters.dropped++;attempt="";} },
    headers() { try {if (!enabled) return {}; if (!attempt) attempt=uuid(); return {"X-Analytics-Attempt":attempt};} catch (_) {counters.dropped++;return {};} },
    observeResult,
    health() { return {...counters,active}; }
  };
})();
