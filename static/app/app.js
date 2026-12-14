		   const ANALYSIS_ID_FIELD = 'analysis' + '_id';
	   let resizeTimeout = null;
   let charts = {
       timeDensity: null,
       hourDistribution: null,
       wordCloud: null,
       dateDensity: null
   };
		   let currentBvid = '';
		   let processedBvid = '';
		   let currentAnalysisId = '';
		   let currentReportId = '';
		   let currentResultSnapshot = null;
		   let currentContentAnalysis = null;
		   let currentDeepAnalysis = null;
		   let currentCommentJointAnalysis = null;
		   let currentCommentUploadReady = false;
		   let currentFullComprehensiveAnalysis = null;
		   let currentFullSubtitleReady = false;
		   let currentFullCommentReady = false;
		   let eventSource = null;
		   let latestWordCloudData = null;
		   let wordCloudResizeTimer = null;
   const CUSTOM_API_STORAGE_KEY = 'biliDanmakuCustomApiConfigV1';
   let savedCustomApiConfig = null;


   let opsVisitMemory = null;
   function opsVisitContext() {
       const now = Date.now();
       let stored = opsVisitMemory;
       try { stored = JSON.parse(localStorage.getItem('danmuOpsVisitV1') || 'null') || stored; } catch (_) {}
       if (!stored || now - stored.last > 30 * 60 * 1000 || now - stored.created > 24 * 60 * 60 * 1000) {
           const bytes = new Uint8Array(16);
           crypto.getRandomValues(bytes);
           let source = '';
           try { source = new URL(document.referrer).hostname; } catch (_) {}
           if (source === location.hostname) source = '';
           const query = new URLSearchParams(location.search);
           const marker = name => /^[A-Za-z0-9_-]{1,80}$/.test(query.get(name) || '') ? query.get(name) : '';
           let firstSeenDays = null;
           try {
               const today = new Date().toISOString().slice(0, 10);
               const firstSeen = localStorage.getItem('danmuFirstSeenV1') || today;
               localStorage.setItem('danmuFirstSeenV1', firstSeen);
               firstSeenDays = Math.max(0, Math.round((Date.parse(today) - Date.parse(firstSeen)) / 86400000));
           } catch (_) {}
           stored = {id: Array.from(bytes, b => b.toString(16).padStart(2, '0')).join(''),
               source, entry: location.pathname, content: marker('ops_content'), position: marker('ops_position'),
               first_seen_days: firstSeenDays, created: now};
       }
       stored.last = now;
       opsVisitMemory = stored;
       try { localStorage.setItem('danmuOpsVisitV1', JSON.stringify(stored)); } catch (_) {}
       document.cookie = `danmu_ops_visit=${stored.id}; Path=/; Max-Age=1800; SameSite=Lax; Secure`;
       return stored;
   }

   function trackOpsEvent(eventName, meta = {}) {
       const name = String(eventName || '').trim();
       if (!name) {
           return;
       }
       try {
           const payload = {
               event: name,
               meta: {
                   path: window.location.pathname,
                   bvid: currentBvid || processedBvid || INITIAL_BVID || '',
                   analysis_id: currentAnalysisId || '',
                   report_id: currentReportId || '',
                   ...meta,
                   visit: opsVisitContext()
               }
           };
           const body = JSON.stringify(payload);
           if (navigator.sendBeacon) {
               const blob = new Blob([body], { type: 'application/json' });
               if (navigator.sendBeacon('/api/v2/dashboard-events', blob)) {
                   return;
               }
           }
           fetch('/api/v2/dashboard-events', {
               method: 'POST',
               headers: { 'Content-Type': 'application/json' },
               body,
               keepalive: true
           }).catch(() => {});
       } catch (_error) {
       }
   }

   function uiReason(message) {
       const text = String(message || '');
       const rules = [
           [/412|限制/, 'upstream_blocked'], [/不可见|不存在|62002|62012|-404/, 'video_unavailable'],
           [/超时|timeout/i, 'timeout'], [/频繁|429/, 'rate_limited'], [/有效的\s*BV|BV号/, 'invalid_input'],
           [/未找到|请重新上传|请先解析/, 'missing_material'], [/JSON|格式|扩展名|TXT|SRT/i, 'bad_file'],
           [/跨域|网络|访问该接口|Failed to fetch/i, 'network'], [/HTTP 40[13]|Key|密钥|鉴权|auth/i, 'auth'],
       ];
       const hit = rules.find(([pattern]) => pattern.test(text));
       return hit ? hit[1] : 'other';
   }

   function trackShownError(eventName, message) {
       trackOpsEvent(eventName, { reason: uiReason(message) });
   }

   function initOpsEventTracking() {
       trackOpsEvent('visit_start');
       document.addEventListener('click', event => {
           const target = event.target.closest('[data-ops-event]');
           if (!target || target.disabled || target.getAttribute('aria-disabled') === 'true') {
               return;
           }
           trackOpsEvent(target.dataset.opsEvent || '');
       });
   }

   function initCoffeeModal() {
       const modal = document.getElementById('coffeeModal');
       const openButton = document.querySelector('[data-open-coffee]');
       if (!modal || !openButton) {
           return;
       }
       const closeButtons = modal.querySelectorAll('[data-close-coffee]');
       const openModal = () => {
           modal.hidden = false;
           modal.setAttribute('aria-hidden', 'false');
       };
       const closeModal = () => {
           modal.hidden = true;
           modal.setAttribute('aria-hidden', 'true');
           openButton.focus({ preventScroll: true });
       };
       openButton.addEventListener('click', openModal);
       closeButtons.forEach(button => button.addEventListener('click', closeModal));
       document.addEventListener('keydown', event => {
           if (event.key === 'Escape' && !modal.hidden) {
               closeModal();
           }
       });
   }

   function initShareCardLightbox() {
       const lightbox = document.getElementById('shareCardLightbox');
       const lightboxImage = document.getElementById('shareCardLightboxImage');
       if (!lightbox || !lightboxImage) {
           return;
       }
       const mobileQuery = window.matchMedia('(max-width: 760px), (hover: none) and (pointer: coarse)');
       let previousOverflow = '';
       const isMobilePreview = () => mobileQuery.matches;
       const closeLightbox = () => {
           lightbox.hidden = true;
           lightbox.setAttribute('aria-hidden', 'true');
           lightboxImage.removeAttribute('src');
           document.documentElement.style.overflow = previousOverflow;
       };
       const openLightbox = image => {
           const source = image?.getAttribute('src');
           if (!source || !isMobilePreview()) {
               return;
           }
           previousOverflow = document.documentElement.style.overflow;
           lightboxImage.src = source;
           lightbox.hidden = false;
           lightbox.setAttribute('aria-hidden', 'false');
           document.documentElement.style.overflow = 'hidden';
       };

       document.addEventListener('click', event => {
           const closeTarget = event.target.closest('[data-close-share-card-lightbox]');
           if (closeTarget) {
               closeLightbox();
               return;
           }
           if (!lightbox.hidden && event.target === lightbox) {
               closeLightbox();
               return;
           }
           const image = event.target.closest('[data-share-card-img]');
           if (!image) {
               return;
           }
           if (!isMobilePreview()) {
               return;
           }
           event.preventDefault();
           openLightbox(image);
       });

       document.addEventListener('keydown', event => {
           if (event.key === 'Escape' && !lightbox.hidden) {
               closeLightbox();
           }
       });
   }

   function isAutomatedClient() {
       return navigator.webdriver === true
           || /bot|spider|crawl|slurp|headless|lighthouse|preview/i.test(navigator.userAgent || '');
   }

   document.addEventListener('DOMContentLoaded', function() {
       initOpsEventTracking();
       initCoffeeModal();
       initShareCardLightbox();
       if (window.marked && typeof window.marked.use === 'function') {
           window.marked.use({
               breaks: true,
               gfm: true,
               mangle: false,
               headerIds: false
           });
       }

       if (IS_RESULT_PAGE) {
           initCharts();
           initAnalysisTabs();
           initCustomApiConfig();
       }

       const bvidInput = document.getElementById('bvid');
       if (bvidInput) {
           bvidInput.addEventListener('keypress', function(e) {
               if (e.key === 'Enter') {
                   downloadDanmaku({ source: 'enter' });
               }
           });

           if (IS_RESULT_PAGE) {
               if (INITIAL_BVID.trim()) {
                   bvidInput.value = INITIAL_BVID.trim();
               }
               if (INITIAL_REPORT_ID.trim()) {
                   setTimeout(() => loadSavedReport(INITIAL_REPORT_ID.trim()), 80);
               } else if (INITIAL_BVID.trim() && !isAutomatedClient()) {
                   setTimeout(downloadDanmaku, 80);
               }
           }
       }
   });

		   function addLog(message, type = 'info') {
	       const logContainer = document.getElementById('logContainer');
	       if (!logContainer) {
	           return;
	       }
	       const time = new Date().toLocaleTimeString();
	       const logClass = type === 'error' ? 'log-error' : 
	                      type === 'success' ? 'log-success' : 
	                      type === 'api' ? 'log-api' : '';
	       
	       const logEntry = document.createElement('div');
	       logEntry.className = 'log-entry';
	       const timeSpan = document.createElement('span');
	       timeSpan.className = 'log-time';
	       timeSpan.textContent = `[${time}] `;
	       const messageSpan = document.createElement('span');
	       messageSpan.className = logClass;
	       messageSpan.textContent = message;
	       logEntry.append(timeSpan, messageSpan);
	       
	       logContainer.appendChild(logEntry);
		       logContainer.scrollTop = logContainer.scrollHeight;
		   }

		   function escapeHTML(value) {
		       return String(value ?? '').replace(/[&<>"']/g, char => ({
		           '&': '&amp;',
		           '<': '&lt;',
		           '>': '&gt;',
		           '"': '&quot;',
		           "'": '&#39;'
		       }[char]));
		   }

		   function renderMarkdownInline(value) {
		       const raw = String(value ?? '').trim();
		       if (!raw) {
		           return '';
		       }

		       const safeText = escapeHTML(raw);
		       if (window.marked && typeof window.marked.parseInline === 'function') {
		           return window.marked.parseInline(safeText);
		       }

		       return safeText
		           .replace(/`([^`]+)`/g, '<code>$1</code>')
		           .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
		           .replace(/\*([^*]+)\*/g, '<em>$1</em>');
		   }

		   function renderMarkdownBlock(value) {
		       const raw = String(value ?? '').trim();
		       if (!raw) {
		           return '<p>暂无内容</p>';
		       }

		       const safeText = escapeHTML(raw);
		       if (window.marked && typeof window.marked.parse === 'function') {
		           return window.marked.parse(safeText);
		       }

		       return safeText
		           .split(/\n{2,}/)
		           .map(chunk => `<p>${chunk.replace(/\n/g, '<br>')}</p>`)
		           .join('');
		   }

		   function renderTopicTags(items) {
		       const values = Array.isArray(items) ? items.filter(Boolean) : [];
		       if (!values.length) {
		           return '<span class="topic-tag">暂无数据</span>';
		       }
		       return values.map(item => `<span class="topic-tag">${escapeHTML(item)}</span>`).join('');
		   }

		   function renderSuggestionItems(items) {
		       const values = Array.isArray(items) ? items.filter(Boolean) : [];
		       if (!values.length) {
		           return '<li class="suggestion-item"><span class="suggestion-item-content">暂无建议</span></li>';
		       }
		       return values.map(item => `
		           <li class="suggestion-item">
		               <span class="suggestion-item-content">${renderMarkdownInline(item)}</span>
		           </li>
		       `).join('');
		   }

   function retentionDays() {
       const parsed = Number.parseInt(REPORT_CONFIG.retention_days, 10);
       return Number.isFinite(parsed) && parsed > 0 ? parsed : 30;
   }

   function clearCurrentAnalysisState() {
       currentContentAnalysis = null;
       currentDeepAnalysis = null;
       currentCommentJointAnalysis = null;
       currentCommentUploadReady = false;
       currentFullComprehensiveAnalysis = null;
       currentFullSubtitleReady = false;
       currentFullCommentReady = false;
   }

   function clearRenderedAnalysisState() {
       clearCurrentAnalysisState();
       document.getElementById('analysisResults').innerHTML = '';
       document.getElementById('deepAnalysisResults').innerHTML = '';
       document.getElementById('commentAnalysisResults').innerHTML = '';
       document.getElementById('fullAnalysisResults').innerHTML = '';
       setCommentUploadStatus(null);
       updateFullUploadStatus();
       document.getElementById('logContainer').innerHTML = '';
       closeLogStream();
   }

   function shouldPreserveCurrentReport(nextBvid) {
       return Boolean(currentReportId && currentBvid && currentBvid === nextBvid);
   }

   function resetForFreshResult(nextBvid, { preserveReport = false } = {}) {
       processedBvid = nextBvid || '';
       currentBvid = nextBvid || '';
       currentAnalysisId = '';
       currentResultSnapshot = null;
       clearCurrentAnalysisState();
       if (!preserveReport) {
           currentReportId = '';
       }
       clearRenderedAnalysisState();
   }

   function createAnalysisResultCard(loadingText) {
       const card = document.createElement('div');
       card.className = 'analysis-result-card';
       card.innerHTML = `
           <div class="analysis-loading">
               <div class="loading-spinner"></div>
               <div>${escapeHTML(loadingText)}</div>
           </div>
           <div class="analysis-content" style="display: none;"></div>
       `;
       return card;
   }

   function shareReportLink(reportId, bvid) {
       const url = new URL('/result', window.location.origin);
       if (bvid) {
           url.searchParams.set('bvid', bvid);
       }
       url.searchParams.set('report', reportId);
       return url.toString();
   }

   function setMetaContent(selector, content) {
       const node = document.head.querySelector(selector);
       if (node) {
           node.setAttribute('content', content);
       }
   }

   function setLinkHref(selector, href) {
       const node = document.head.querySelector(selector);
       if (node) {
           node.setAttribute('href', href);
       }
   }

   function normalizeImageUrl(url) {
       const value = String(url || '').trim();
       if (value.startsWith('//')) {
           return `https:${value}`;
       }
       if (value.startsWith('http://')) {
           return `https://${value.slice(7)}`;
       }
       return value;
   }

   function proxiedVideoCoverUrl(bvid, videoInfo) {
       const normalizedBvid = String(bvid || currentBvid || '').trim();
       const hasCover = Boolean(
           videoInfo?.app_cover_url ||
           videoInfo?.cover_url ||
           videoInfo?.web_cover_url ||
           videoInfo?.first_frame_url
       );
       return normalizedBvid && hasCover
           ? `/api/v2/video-cover/${encodeURIComponent(normalizedBvid)}.jpg`
           : '';
   }

   function videoCoverUrl(videoInfo, bvid) {
       return proxiedVideoCoverUrl(bvid, videoInfo) || normalizeImageUrl(
           videoInfo?.app_cover_url ||
           videoInfo?.cover_url ||
           videoInfo?.web_cover_url ||
           videoInfo?.first_frame_url ||
           ''
       );
   }

   function updateRuntimeSeo(videoInfo, bvid) {
       const title = String(videoInfo?.title || '').trim();
       const author = String(videoInfo?.author || '').trim();
       const normalizedBvid = String(bvid || currentBvid || '').trim();
       if (!normalizedBvid && !title) {
           return;
       }
       const titleSubject = title && author ? `${title} - ${author}` : title;
       const isEnglishPage = UI_LANGUAGE === 'en';
       const pageTitle = isEnglishPage
           ? (title
           ? `${titleSubject} | ${normalizedBvid} | Bilibili Danmaku Analysis | Xiaoliu BOT danmuku`
           : `${normalizedBvid} | Bilibili Danmaku Analysis | Xiaoliu BOT danmuku`)
           : (title
           ? `${titleSubject}｜${normalizedBvid}｜Bilibili弹幕解析下载｜小刘BOT danmuku`
           : `${normalizedBvid}｜Bilibili弹幕解析下载｜小刘BOT danmuku`);
       const description = isEnglishPage
           ? (title
           ? `Analyze Bilibili danmaku for ${title} (${normalizedBvid}), download CSV/TXT files, and view word cloud, density charts, engagement stats, and AI analysis.`
           : `Analyze Bilibili danmaku for ${normalizedBvid}, download CSV/TXT files, and view word cloud, density charts, engagement stats, and AI analysis.`)
           : (title
           ? `在线解析《${title}》（${normalizedBvid}）的 Bilibili 弹幕，下载 CSV/TXT，查看词云、时间分布、互动统计和 AI 弹幕分析。`
           : `在线解析 ${normalizedBvid} 的 Bilibili 弹幕，下载 CSV/TXT，查看词云、时间分布、互动统计和 AI 弹幕分析。`);
       const canonicalUrl = `${window.location.origin}/result?bvid=${encodeURIComponent(normalizedBvid)}`;
       document.title = pageTitle;
       setMetaContent('meta[name="description"]', description);
       setMetaContent('meta[property="og:title"]', pageTitle);
       setMetaContent('meta[property="og:description"]', description);
       setMetaContent('meta[property="og:url"]', canonicalUrl);
       setMetaContent('meta[name="twitter:title"]', pageTitle);
       setMetaContent('meta[name="twitter:description"]', description);
       const coverUrl = videoCoverUrl(videoInfo, normalizedBvid);
       if (coverUrl) {
           const absoluteCoverUrl = new URL(coverUrl, window.location.origin).toString();
           setMetaContent('meta[property="og:image"]', absoluteCoverUrl);
           setMetaContent('meta[property="og:image:secure_url"]', absoluteCoverUrl);
           setMetaContent('meta[name="twitter:image"]', absoluteCoverUrl);
       }
       if (!/[?&]report=/.test(document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '')) {
           setLinkHref('link[rel="canonical"]', canonicalUrl);
       }
   }

   function shareReportPanelMarkup(kind) {
       return `
           <section class="share-report-panel" data-report-kind="${escapeHTML(kind)}">
               <div class="share-report-head">
                   <h4 class="share-report-title">分享报告</h4>
                   <p class="share-report-copy">保留当前分析结果，生成一个可分享的结果页链接。</p>
               </div>
               <div class="share-report-actions">
                   <button type="button" class="share-report-btn secondary-button" onclick="saveSharedReport('${escapeHTML(kind)}')" data-ops-event="share_report_click">分享报告</button>
                   <span class="share-report-status" data-share-status></span>
               </div>
               <div class="share-report-output" data-share-output hidden>
                   <div class="share-report-link-row">
                       <input type="text" class="share-report-link" data-share-link readonly>
                       <button type="button" class="download-action-button download-action-button--secondary share-report-copy-btn" onclick="copySharedReportLink(this)" data-ops-event="share_copy_link_click">复制链接</button>
                   </div>
                   <p class="share-report-meta">报告将在服务器存储 ${retentionDays()} 天，到期后链接会失效。</p>
                   <div class="share-report-media-row">
                       <div class="share-report-qr-wrap">
                           <div class="share-report-qr" data-share-qr aria-hidden="true"></div>
                           <div class="share-report-qr-note">扫码可直接打开当前分享</div>
                       </div>
                       <figure class="share-card-preview" data-share-card-preview>
                           <div class="share-card-placeholder" data-share-card-placeholder>正在生成分享卡片</div>
                           <div class="share-card-frame" data-share-card-frame hidden>
                               <img class="share-card-image" data-share-card-img alt="弹幕解析结果分享卡片">
                               <button type="button" class="share-card-download" data-share-card-download onclick="downloadShareCard(this)" aria-label="下载分享卡片" title="下载图片" data-ops-event="share_card_download_click" disabled>
                                   <svg viewBox="0 0 24 24" aria-hidden="true">
                                       <path d="M12 3v10m0 0 4-4m-4 4-4-4M5 15v3a3 3 0 0 0 3 3h8a3 3 0 0 0 3-3v-3" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"></path>
                                   </svg>
                               </button>
                           </div>
                       </figure>
                   </div>
               </div>
           </section>
       `;
   }

   function ensureShareReportPanel(target, kind) {
       const container = target?.querySelector?.('.analysis-content') || target;
       if (!container || container.querySelector(`.share-report-panel[data-report-kind="${kind}"]`)) {
           return;
       }
       container.insertAdjacentHTML('beforeend', shareReportPanelMarkup(kind));
   }

   function updateShareStatus(panel, text = '', tone = 'idle') {
       const status = panel?.querySelector('[data-share-status]');
       if (!status) {
           return;
       }
       status.textContent = text;
       status.classList.remove('is-error', 'is-success');
       if (tone === 'error') {
           status.classList.add('is-error');
       } else if (tone === 'success') {
           status.classList.add('is-success');
       }
   }

   function renderShareQr(target, link) {
       if (!target) {
           return;
       }
       target.innerHTML = '';
       if (!link) {
           return;
       }
       if (!window.QRCode) {
           target.innerHTML = '<div class="share-report-qr-error">二维码暂时不可用</div>';
           return;
       }
       try {
           new window.QRCode(target, {
               text: link,
               // Drawn large and scaled down by CSS, so it stays sharp at any displayed size.
               width: 320,
               height: 320,
               colorDark: '#171a1f',
               colorLight: '#ffffff',
               correctLevel: window.QRCode.CorrectLevel ? window.QRCode.CorrectLevel.M : undefined
           });
       } catch (_error) {
           target.innerHTML = '<div class="share-report-qr-error">二维码生成失败</div>';
       }
   }

   function clearShareCard(panel) {
       const preview = panel?.querySelector('[data-share-card-preview]');
       const frame = panel?.querySelector('[data-share-card-frame]');
       const image = panel?.querySelector('[data-share-card-img]');
       const placeholder = panel?.querySelector('[data-share-card-placeholder]');
       const downloadButton = panel?.querySelector('[data-share-card-download]');
       if (!preview || !frame || !image || !placeholder || !downloadButton) {
           return;
       }
       if (preview.dataset.cardObjectUrl) {
           URL.revokeObjectURL(preview.dataset.cardObjectUrl);
       }
       preview.dataset.cardObjectUrl = '';
       preview.dataset.shareUrl = '';
       preview.dataset.renderToken = '';
       image.removeAttribute('src');
       frame.hidden = true;
       placeholder.textContent = '正在生成分享卡片';
       placeholder.hidden = false;
       downloadButton.disabled = true;
   }

   async function renderShareCard(panel, shareUrl) {
       const preview = panel?.querySelector('[data-share-card-preview]');
       const frame = panel?.querySelector('[data-share-card-frame]');
       const image = panel?.querySelector('[data-share-card-img]');
       const placeholder = panel?.querySelector('[data-share-card-placeholder]');
       const downloadButton = panel?.querySelector('[data-share-card-download]');
       if (!preview || !frame || !image || !placeholder || !downloadButton) {
           return;
       }
       if (!shareUrl || !currentResultSnapshot?.video_info || !currentBvid) {
           clearShareCard(panel);
           return;
       }
       if (preview.dataset.shareUrl === shareUrl && image.getAttribute('src')) {
           return;
       }
       if (!window.DanmukuReportCard) {
           placeholder.textContent = '分享卡片暂时不可用';
           placeholder.hidden = false;
           frame.hidden = true;
           downloadButton.disabled = true;
           return;
       }

       const renderToken = `${Date.now()}-${Math.random()}`;
       preview.dataset.renderToken = renderToken;
       preview.dataset.shareUrl = shareUrl;
       placeholder.textContent = '正在生成分享卡片';
       placeholder.hidden = false;
       frame.hidden = true;
       downloadButton.disabled = true;
       const slowTimer = window.setTimeout(() => {
           if (preview.dataset.renderToken === renderToken && !image.getAttribute('src')) {
               placeholder.textContent = '仍在生成分享卡片，请稍候...';
           }
       }, 4000);

       try {
           const cardPromise = window.DanmukuReportCard.createReportCardBlob({
                   backgroundUrl: REPORT_CARD_BACKGROUND_URL,
                   bvid: currentBvid,
                   videoInfo: currentResultSnapshot.video_info,
                   shareUrl
               });
           const timeoutPromise = new Promise((_, reject) => {
               window.setTimeout(() => reject(new Error('分享卡片生成超时')), 20000);
           });
           const blob = await Promise.race([cardPromise, timeoutPromise]);
           if (!blob) {
               throw new Error('图片生成失败');
           }
           if (preview.dataset.renderToken !== renderToken) {
               return;
           }
           if (preview.dataset.cardObjectUrl) {
               URL.revokeObjectURL(preview.dataset.cardObjectUrl);
           }
           const objectUrl = URL.createObjectURL(blob);
           preview.dataset.cardObjectUrl = objectUrl;
           image.onload = () => {
               if (preview.dataset.renderToken !== renderToken) {
                   return;
               }
               window.clearTimeout(slowTimer);
               placeholder.hidden = true;
               frame.hidden = false;
               downloadButton.disabled = false;
           };
           image.onerror = () => {
               if (preview.dataset.renderToken !== renderToken) {
                   return;
               }
               window.clearTimeout(slowTimer);
               placeholder.textContent = '分享卡片暂时不可用';
               placeholder.hidden = false;
               frame.hidden = true;
               downloadButton.disabled = true;
           };
           image.src = objectUrl;
       } catch (_error) {
           if (preview.dataset.renderToken !== renderToken) {
               return;
           }
           window.clearTimeout(slowTimer);
           placeholder.textContent = '分享卡片暂时不可用';
           placeholder.hidden = false;
           frame.hidden = true;
           downloadButton.disabled = true;
       }
   }

   function refreshSharePanels() {
       const hasReport = Boolean(currentReportId && currentBvid);
       const link = hasReport ? shareReportLink(currentReportId, currentBvid) : '';
       document.querySelectorAll('.share-report-panel').forEach(panel => {
           const output = panel.querySelector('[data-share-output]');
           const input = panel.querySelector('[data-share-link]');
           if (!output || !input) {
               return;
           }
           if (!hasReport) {
               output.hidden = true;
               input.value = '';
               renderShareQr(panel.querySelector('[data-share-qr]'), '');
               clearShareCard(panel);
               return;
           }
           output.hidden = false;
           input.value = link;
           renderShareQr(panel.querySelector('[data-share-qr]'), link);
           renderShareCard(panel, link);
       });
   }

   async function copyTextToClipboard(text, fallbackInput) {
       if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
           await navigator.clipboard.writeText(text);
           return;
       }
       const input = fallbackInput || document.createElement('textarea');
       let shouldRemove = false;
       if (!fallbackInput) {
           input.value = text;
           input.setAttribute('readonly', '');
           input.style.position = 'fixed';
           input.style.left = '-9999px';
           input.style.top = '-9999px';
           document.body.appendChild(input);
           shouldRemove = true;
       }
       input.select();
       const copied = document.execCommand('copy');
       if (shouldRemove) {
           input.remove();
       }
       if (!copied) {
           throw new Error('copy failed');
       }
   }

   async function copySharedReportLink(button) {
       const panel = button.closest('.share-report-panel');
       const input = panel?.querySelector('[data-share-link]');
       if (!input || !input.value) {
           return;
       }
       try {
           await copyTextToClipboard(input.value, input);
           updateShareStatus(panel, '分享链接已复制', 'success');
       } catch (_error) {
           updateShareStatus(panel, '复制失败，请手动复制链接', 'error');
       }
   }

   async function copySharedReportLinkAutomatically(panel) {
       const input = panel?.querySelector('[data-share-link]');
       if (!input || !input.value) {
           return;
       }
       try {
           await copyTextToClipboard(input.value, input);
           updateShareStatus(panel, '分享链接已复制', 'success');
       } catch (_error) {
           updateShareStatus(panel, '自动复制失败，请手动复制链接', 'error');
       }
   }

   async function downloadShareCard(button) {
       const panel = button.closest('.share-report-panel');
       const image = panel?.querySelector('[data-share-card-img]');
       if (!image || !image.getAttribute('src')) {
           return;
       }
       const link = document.createElement('a');
          link.href = image.src;
       link.download = `danmuku-report-${currentBvid || 'share'}.jpg`;
       document.body.appendChild(link);
       link.click();
       link.remove();
   }

   window.addEventListener('beforeunload', () => {
       document.querySelectorAll('[data-share-card-preview]').forEach(preview => {
           if (preview.dataset.cardObjectUrl) {
               URL.revokeObjectURL(preview.dataset.cardObjectUrl);
           }
       });
   });

   function buildDateDensitySnapshot(data, videoPublishTime) {
       const publishDate = new Date(videoPublishTime);
       publishDate.setHours(0, 0, 0, 0);
       const dates = (Array.isArray(data) ? data : [])
           .map(item => new Date(item.send_time))
           .filter(item => !Number.isNaN(item.getTime()));
       if (!dates.length) {
           return { mode: 'day', points: [] };
       }
       const maxDate = new Date(Math.max.apply(null, dates));
       const daySpan = Math.ceil((maxDate - publishDate) / (1000 * 60 * 60 * 24));
       let mode = 'day';
       let grouped = [];
       if (daySpan <= 31) {
           mode = 'day';
           grouped = groupByDay(data).map(item => ({
               timeLabel: item.timeLabel,
               count: item.count
           }));
       } else if (daySpan <= 90) {
           mode = 'week';
           grouped = groupByWeek(data, publishDate).map(item => ({
               timeLabel: item.timeLabel,
               displayLabel: item.displayLabel,
               count: item.count
           }));
       } else {
           mode = 'month';
           grouped = groupByMonth(data).map(item => ({
               timeLabel: item.timeLabel,
               count: item.count
           }));
       }
       return { mode, points: grouped };
   }

   function buildResultSnapshotFromDownload(data) {
       return {
           video_info: data.video_info || {},
           charts: {
               time_density: Array.isArray(data.analysis?.time_density) ? data.analysis.time_density : [],
               hour_distribution: Array.isArray(data.analysis?.hour_distribution) ? data.analysis.hour_distribution : [],
               word_cloud: Array.isArray(data.analysis?.word_cloud) ? data.analysis.word_cloud : [],
               date_density: data.analysis?.date_density || buildDateDensitySnapshot(data.danmaku_list || [], data.video_info?.publish_time || ''),
               highlights: data.analysis?.highlights || null
           }
       };
   }

   function renderDateDensityFromSnapshot(snapshot) {
       const data = snapshot || { mode: 'day', points: [] };
       const points = Array.isArray(data.points) ? data.points : [];
       let xAxisLabel = {};
       let tooltipFormatter = () => '暂无数据';

       if (data.mode === 'week') {
           xAxisLabel = {
               formatter: (value, index) => points[index]?.displayLabel || value
           };
           tooltipFormatter = function(params) {
               const item = points[params[0].dataIndex];
               if (!item) {
                   return '暂无数据';
               }
               return `${item.displayLabel}<br/>${item.timeLabel}<br/>弹幕数：${item.count}`;
           };
       } else if (data.mode === 'month') {
           xAxisLabel = {
               formatter: value => {
                   const date = new Date(value);
                   return `${(date.getFullYear() % 100).toString().padStart(2, '0')}-${(date.getMonth() + 1).toString().padStart(2, '0')}`;
               }
           };
           tooltipFormatter = function(params) {
               const date = new Date(params[0].name);
               return `20${(date.getFullYear() % 100).toString().padStart(2, '0')}年${date.getMonth() + 1}月<br/>弹幕数：${params[0].value}`;
           };
       } else {
           xAxisLabel = {
               formatter: value => {
                   const date = new Date(value);
                   return `${(date.getMonth() + 1).toString().padStart(2, '0')}-${date.getDate().toString().padStart(2, '0')}`;
               }
           };
           tooltipFormatter = function(params) {
               const date = new Date(params[0].name);
               return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日<br/>弹幕数：${params[0].value}`;
           };
       }

       const option = {
           grid: {
               top: '10%',
               right: '5%',
               bottom: '20%',
               left: '10%',
               containLabel: true
           },
           tooltip: {
               trigger: 'axis',
               confine: true,
               formatter: tooltipFormatter
           },
           xAxis: {
               type: 'category',
               data: points.map(item => item.timeLabel),
               name: '',
               axisLabel: xAxisLabel
           },
           yAxis: {
               type: 'value',
               name: '弹幕数量'
           },
           series: [{
               data: points.map(item => item.count),
               type: 'bar',
               color: '#00a1d6'
           }]
       };
       charts.dateDensity.setOption(option);
   }

   function renderResultSnapshot(snapshot, { bvid = currentBvid } = {}) {
       if (!snapshot || !snapshot.video_info || !snapshot.charts) {
           return;
       }
       currentResultSnapshot = snapshot;
       const videoInfo = snapshot.video_info;
       updateRuntimeSeo(videoInfo, bvid || currentBvid);
       const videoTitleLink = document.getElementById('videoTitleDisplay');
       videoTitleLink.textContent = videoInfo.title || '';
       videoTitleLink.href = `https://www.bilibili.com/video/${encodeURIComponent(bvid || currentBvid || '')}`;
       const videoLayout = document.querySelector('.video-info-layout');
       const coverFrame = document.getElementById('videoCoverFrame');
       const coverImage = document.getElementById('videoCoverDisplay');
       const coverUrl = videoCoverUrl(videoInfo, bvid || currentBvid);
       if (coverFrame && coverImage) {
           if (coverUrl) {
               coverImage.src = coverUrl;
               coverImage.alt = `${videoInfo.title || '视频'}封面`;
               coverFrame.hidden = false;
               videoLayout?.classList.remove('video-info-layout--no-cover');
           } else {
               coverImage.removeAttribute('src');
               coverFrame.hidden = true;
               videoLayout?.classList.add('video-info-layout--no-cover');
           }
       }
       document.getElementById('videoTypeDisplay').textContent = videoInfo.type || '';
       document.getElementById('videoAuthorDisplay').textContent = videoInfo.author || '';
       document.getElementById('publishTimeDisplay').textContent = videoInfo.publish_time || '';
       document.getElementById('durationDisplay').textContent = videoInfo.duration || '';
       document.getElementById('viewCountDisplay').textContent = formatNumber(Number(videoInfo.view_count || 0));
       document.getElementById('danmakuCountDisplay').textContent = formatNumber(Number(videoInfo.danmaku_count || 0));
       document.getElementById('likeCountDisplay').textContent = formatNumber(Number(videoInfo.like_count || 0));
       document.getElementById('coinCountDisplay').textContent = formatNumber(Number(videoInfo.coin_count || 0));
       document.getElementById('favoriteCountDisplay').textContent = formatNumber(Number(videoInfo.favorite_count || 0));
       document.getElementById('shareCountDisplay').textContent = formatNumber(Number(videoInfo.share_count || 0));
       document.getElementById('videoDescDisplay').textContent = videoInfo.description || '';

       const tagsContainer = document.getElementById('videoTagsDisplay');
       tagsContainer.innerHTML = '';
       (Array.isArray(videoInfo.tags) ? videoInfo.tags : []).forEach(tag => {
           const tagElement = document.createElement('span');
           tagElement.className = 'tag-chip';
           tagElement.textContent = tag;
           tagsContainer.appendChild(tagElement);
       });

       const highlights = snapshot.charts.highlights || deriveHighlights(snapshot.charts.time_density || [], videoInfo);
       renderTimeDensity(snapshot.charts.time_density || [], highlights);
       renderHighlights(highlights, bvid || currentBvid, Number(videoInfo.danmaku_count || 0));
       renderHourDistribution(snapshot.charts.hour_distribution || []);
       renderWordCloud(snapshot.charts.word_cloud || []);
       renderDateDensityFromSnapshot(snapshot.charts.date_density || { mode: 'day', points: [] });
       resizeChartsSoon();
   }

   function renderLiveDownloadResult(data) {
       queueMicrotask(() => window.AnalyticsP1?.observeResult(document.getElementById('result'), '', data.analysis_id || ''));
       const result = document.getElementById('result');
       const analysisContainer = document.getElementById('analysisContainer');
       const buildDownloadHref = (filename) => '/downloads/' + encodeURIComponent(filename || '');
       const csvHref = data.download_urls?.csv || buildDownloadHref(data.csv_filename);
       const txtHref = data.download_urls?.txt || buildDownloadHref(data.txt_filename);
       const friendlyMessage = String(data.message || '').replace('成功下载', '成功获取');
       result.className = 'result success';
       result.style.display = 'block';
       result.innerHTML = `
           <div class="download-status-text">${escapeHTML(friendlyMessage)}</div>
           <div class="download-actions"></div>
       `;
       const actionsContainer = result.querySelector('.download-actions');
       [
           { href: csvHref, className: 'download-action-button download-action-button--primary', label: '下载 CSV', eventName: 'csv_download_click' },
           { href: txtHref, className: 'download-action-button download-action-button--secondary', label: '下载 TXT', eventName: 'txt_download_click' },
       ].forEach((action) => {
           const link = document.createElement('a');
           link.href = action.href;
           link.className = action.className;
           link.textContent = action.label;
           link.dataset.opsEvent = action.eventName;
           actionsContainer.appendChild(link);
       });
	       analysisContainer.style.display = 'block';
	       analysisContainer.setAttribute('aria-busy', 'false');
	       renderResultSnapshot(buildResultSnapshotFromDownload(data), { bvid: currentBvid });
	       setActiveAnalysisTab(getPreferredAnalysisTab());
	   }

   function renderSavedReportBanner(report) {
       const result = document.getElementById('result');
       const analysisContainer = document.getElementById('analysisContainer');
       result.className = 'result success';
       result.style.display = 'block';
       result.innerHTML = `
           <div class="download-status-text">已载入分享报告。若需重新获取弹幕文件或重新分析，请点击上方重新解析。</div>
       `;
       analysisContainer.style.display = 'block';
       analysisContainer.setAttribute('aria-busy', 'false');
   }

   function renderSavedReportCards() {
       const contentContainer = document.getElementById('analysisResults');
       const deepContainer = document.getElementById('deepAnalysisResults');
       const commentContainer = document.getElementById('commentAnalysisResults');
       const fullContainer = document.getElementById('fullAnalysisResults');
       contentContainer.innerHTML = '';
       deepContainer.innerHTML = '';
       commentContainer.innerHTML = '';
       fullContainer.innerHTML = '';

       if (currentContentAnalysis) {
           const contentCard = createAnalysisResultCard('正在载入弹幕分析报告...');
           contentContainer.appendChild(contentCard);
           renderContentAnalysisCard(contentCard, { analysis: currentContentAnalysis });
       }

       if (currentDeepAnalysis) {
           const deepCard = createAnalysisResultCard('正在载入深度分析报告...');
           deepContainer.appendChild(deepCard);
           renderDeepAnalysisCard(deepCard, { analysis: currentDeepAnalysis });
       }

       if (currentCommentJointAnalysis) {
           const commentCard = createAnalysisResultCard('正在载入评论联合分析报告...');
           commentContainer.appendChild(commentCard);
           renderCommentJointAnalysisCard(commentCard, { analysis: currentCommentJointAnalysis });
       }

       if (currentFullComprehensiveAnalysis) {
           const fullCard = createAnalysisResultCard('正在载入全量综合分析报告...');
           fullContainer.appendChild(fullCard);
           renderFullComprehensiveAnalysisCard(fullCard, { analysis: currentFullComprehensiveAnalysis });
       }

	       if (getRequestedAnalysisTab()) {
	           setActiveAnalysisTab(getRequestedAnalysisTab());
	       } else if (currentContentAnalysis) {
	           setActiveAnalysisTab('content');
	       } else if (currentDeepAnalysis) {
	           setActiveAnalysisTab('deep');
       } else if (currentCommentJointAnalysis) {
           setActiveAnalysisTab('comment');
       } else if (currentFullComprehensiveAnalysis) {
           setActiveAnalysisTab('full');
       } else {
           setActiveAnalysisTab('content');
       }
       refreshSharePanels();
   }

   async function loadSavedReport(reportId) {
       const loading = document.getElementById('loading');
       const result = document.getElementById('result');
       const analysisContainer = document.getElementById('analysisContainer');
       loading.style.display = 'block';
       result.style.display = 'none';
       analysisContainer.style.display = 'none';
       analysisContainer.setAttribute('aria-busy', 'true');
       clearRenderedAnalysisState();
       currentAnalysisId = '';
       currentReportId = '';
       currentResultSnapshot = null;

       try {
           const response = await fetch(`/api/v2/reports/${encodeURIComponent(reportId)}`, {
               cache: 'no-store'
           });
           const payload = await readJsonResponse(response, '分享报告已过期或不存在');
           if (!payload.success || !payload.data) {
               throw new Error(payload.error?.message || payload.message || '分享报告已过期或不存在');
           }
           const report = payload.data;
           currentBvid = report.bvid || INITIAL_BVID.trim();
           processedBvid = currentBvid;
           currentReportId = report.report_id || '';
           currentAnalysisId = '';
           currentResultSnapshot = report.snapshot || null;
           currentContentAnalysis = report.content_analysis || null;
           currentDeepAnalysis = report.deep_analysis || null;
           currentCommentJointAnalysis = report.comment_analysis || null;
           currentFullComprehensiveAnalysis = report.full_analysis || null;
           document.getElementById('bvid').value = currentBvid;
           renderSavedReportBanner(report);
           renderResultSnapshot(report.snapshot, { bvid: currentBvid });
           renderSavedReportCards();
       } catch (error) {
           result.className = 'result error';
           result.style.display = 'block';
           result.textContent = error.message || '分享报告已过期或不存在';
           analysisContainer.style.display = 'none';
       } finally {
           loading.style.display = 'none';
           analysisContainer.setAttribute('aria-busy', 'false');
       }
   }

   function ensureAnalysisMaterialsReady() {
       if (currentAnalysisId) {
           return true;
       }
       alert('当前页面是分享报告，请先点击重新解析，获取当前弹幕文件后再继续分析。');
       return false;
   }

   async function saveSharedReport(kind) {
       const panel = document.querySelector(`.share-report-panel[data-report-kind="${kind}"]`);
       if (!currentBvid || !currentResultSnapshot) {
           updateShareStatus(panel, '当前页面还没有可分享的结果', 'error');
           return;
       }
       if (!currentContentAnalysis && !currentDeepAnalysis && !currentCommentJointAnalysis && !currentFullComprehensiveAnalysis) {
           updateShareStatus(panel, '请先完成至少一个分析结果再分享', 'error');
           return;
       }
       const button = panel?.querySelector('.share-report-btn');
       if (button) {
           button.disabled = true;
       }
       updateShareStatus(panel, '正在生成分享链接...', 'idle');
       try {
           const response = await fetch('/api/v2/reports', {
               method: 'POST',
               headers: authHeaders({
                   'Content-Type': 'application/json'
               }),
               body: JSON.stringify({
                   report_id: currentReportId || '',
                   bvid: currentBvid,
                   analysis_id: currentAnalysisId || '',
                   snapshot: currentResultSnapshot,
                   content_analysis: currentContentAnalysis,
                   deep_analysis: currentDeepAnalysis,
                   comment_analysis: currentCommentJointAnalysis,
                   full_analysis: currentFullComprehensiveAnalysis
               })
           });
           const payload = await readJsonResponse(response, '分享报告保存失败，请稍后重试');
           if (!payload.success || !payload.data) {
               throw new Error(payload.error?.message || payload.message || '分享报告保存失败');
           }
           currentReportId = payload.data.report_id;
           refreshSharePanels();
           await copySharedReportLinkAutomatically(panel);
       } catch (error) {
           updateShareStatus(panel, error.message || '分享报告保存失败', 'error');
           trackShownError('error_share_shown', error.message);
       } finally {
           if (button) {
               button.disabled = false;
           }
       }
   }

		   function initAnalysisTabs() {
		       const tabs = Array.from(document.querySelectorAll('.analysis-tab'));
		       if (!tabs.length) {
		           return;
		       }

		       tabs.forEach((tab, index) => {
		           tab.addEventListener('click', () => {
		               setActiveAnalysisTab(tab.dataset.analysisTab);
		           });
		           tab.addEventListener('keydown', (event) => {
		               if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') {
		                   return;
		               }
		               event.preventDefault();
		               const step = event.key === 'ArrowRight' ? 1 : -1;
		               const nextTab = tabs[(index + step + tabs.length) % tabs.length];
		               nextTab.focus();
		               setActiveAnalysisTab(nextTab.dataset.analysisTab);
		           });
		       });

		       setActiveAnalysisTab(getPreferredAnalysisTab());
		   }

           function getRequestedAnalysisTab() {
               try {
                   const value = new URL(window.location.href).searchParams.get('analysis');
                   return ['content', 'deep', 'comment', 'full'].includes(value) ? value : '';
               } catch (error) {
                   return '';
               }
           }

           function getPreferredAnalysisTab(fallback = 'content') {
               return getRequestedAnalysisTab() || fallback;
           }

		   function setActiveAnalysisTab(tabName) {
		       document.querySelectorAll('.analysis-tab').forEach(tab => {
		           const active = tab.dataset.analysisTab === tabName;
		           tab.classList.toggle('is-active', active);
		           tab.setAttribute('aria-selected', active ? 'true' : 'false');
		           tab.tabIndex = active ? 0 : -1;
		       });

		       document.querySelectorAll('.analysis-panel').forEach(panel => {
		           panel.hidden = panel.dataset.analysisPanel !== tabName;
		       });
		   }

   function defaultCustomApiConfig() {
       return {
           model: {
               baseUrl: '',
               model: '',
               apiKey: '',
               contextWindow: 128000,
               maxTokens: 4000,
               verified: false,
               lastVerifiedAt: '',
               lastError: ''
           },
           sampling: {
               sampleMode: 'full',
               contentMaxSamples: Number(ANALYSIS_CONFIG.content_max_samples || 1000),
               deepMaxSamples: Number(ANALYSIS_CONFIG.deep_max_samples || 1000),
               headSamples: Number(ANALYSIS_CONFIG.head_samples || 200),
               peakBucketCount: Number(ANALYSIS_CONFIG.peak_bucket_count || 10),
               peakWindowSeconds: Number(ANALYSIS_CONFIG.peak_window_seconds || 10),
               peakSamplesPerBucket: Number(ANALYSIS_CONFIG.peak_samples_per_bucket || 20)
           }
       };
   }

   function mergeCustomApiConfig(saved) {
       const defaults = defaultCustomApiConfig();
       const next = saved && typeof saved === 'object' ? saved : {};
       const savedSampleMode = String(next?.sampling?.sampleMode || '').trim().toLowerCase();
       return {
           model: {
               ...defaults.model,
               ...(next.model || {})
           },
           sampling: {
               ...defaults.sampling,
               ...(next.sampling || {}),
               sampleMode: savedSampleMode === 'balanced' ? 'balanced' : 'full'
           }
       };
   }

   function loadCustomApiConfig() {
       try {
           const raw = window.localStorage.getItem(CUSTOM_API_STORAGE_KEY);
           if (!raw) {
               return defaultCustomApiConfig();
           }
           return mergeCustomApiConfig(JSON.parse(raw));
       } catch (_error) {
           return defaultCustomApiConfig();
       }
   }

   function saveCustomApiConfigToStorage(config) {
       window.localStorage.setItem(CUSTOM_API_STORAGE_KEY, JSON.stringify(config));
       savedCustomApiConfig = mergeCustomApiConfig(config);
   }

   function clearCustomApiConfigFromStorage() {
       window.localStorage.removeItem(CUSTOM_API_STORAGE_KEY);
       savedCustomApiConfig = defaultCustomApiConfig();
   }

   function modelFieldsAreComplete(modelConfig) {
       return Boolean(
           String(modelConfig.baseUrl || '').trim() &&
           String(modelConfig.model || '').trim() &&
           String(modelConfig.apiKey || '').trim()
       );
   }

   function modelFieldsAreEmpty(modelConfig) {
       return !String(modelConfig.baseUrl || '').trim() &&
           !String(modelConfig.model || '').trim() &&
           !String(modelConfig.apiKey || '').trim();
   }

   function getSavedVerifiedCustomModelConfig() {
       if (!savedCustomApiConfig) {
           return null;
       }
       if (!modelFieldsAreComplete(savedCustomApiConfig.model)) {
           return null;
       }
       return savedCustomApiConfig.model.verified ? savedCustomApiConfig.model : null;
   }

   function currentSamplingMode() {
       const checked = document.querySelector('input[name="samplingMode"]:checked');
       return checked ? checked.value : 'balanced';
   }

   function positiveInteger(value, fallback) {
       const parsed = Number.parseInt(value, 10);
       return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
   }

   function getCurrentSamplingConfig() {
       const defaults = defaultCustomApiConfig().sampling;
       return {
           sampleMode: currentSamplingMode(),
           contentMaxSamples: positiveInteger(document.getElementById('contentMaxSamples').value, defaults.contentMaxSamples),
           deepMaxSamples: positiveInteger(document.getElementById('deepMaxSamples').value, defaults.deepMaxSamples),
           headSamples: positiveInteger(document.getElementById('headSamples').value, defaults.headSamples),
           peakBucketCount: positiveInteger(document.getElementById('peakBucketCount').value, defaults.peakBucketCount),
           peakWindowSeconds: positiveInteger(document.getElementById('peakWindowSeconds').value, defaults.peakWindowSeconds),
           peakSamplesPerBucket: positiveInteger(document.getElementById('peakSamplesPerBucket').value, defaults.peakSamplesPerBucket)
       };
   }

   function buildAnalysisRequestOptions() {
       const sampling = (savedCustomApiConfig || defaultCustomApiConfig()).sampling;
       return {
           sample_mode: sampling.sampleMode,
           content_max_samples: sampling.contentMaxSamples,
           deep_max_samples: sampling.deepMaxSamples,
           head_samples: sampling.headSamples,
           peak_bucket_count: sampling.peakBucketCount,
           peak_window_seconds: sampling.peakWindowSeconds,
           peak_samples_per_bucket: sampling.peakSamplesPerBucket
       };
   }

   function setCollapsedStatus(text, status = 'idle') {
       const el = document.getElementById('customApiCollapsedStatus');
       if (!el) {
           return;
       }
       el.textContent = text;
       el.dataset.status = status;
   }

   function setConnectionStatus(text, status = 'idle') {
       const el = document.getElementById('customApiConnectionStatus');
       if (!el) {
           return;
       }
       el.dataset.status = status;
       const textNode = el.querySelector('.connection-indicator-text');
       if (textNode) {
           textNode.textContent = text;
       }
       setCollapsedStatus(text, status);
   }

   function updateSamplingFieldsVisibility() {
       const balanceFields = document.getElementById('samplingBalanceFields');
       if (!balanceFields) {
           return;
       }
       balanceFields.hidden = currentSamplingMode() !== 'balanced';
   }

   function populateCustomApiForm(config) {
       const next = mergeCustomApiConfig(config);
       document.getElementById('customApiBaseUrl').value = next.model.baseUrl || '';
       document.getElementById('customApiModel').value = next.model.model || '';
       document.getElementById('customApiKey').value = next.model.apiKey || '';
       document.getElementById('customApiContextWindow').value = Number(next.model.contextWindow || 128000);
       document.getElementById('customApiMaxTokens').value = Number(next.model.maxTokens || 4000);
       document.getElementById('contentMaxSamples').value = Number(next.sampling.contentMaxSamples);
       document.getElementById('deepMaxSamples').value = Number(next.sampling.deepMaxSamples);
       document.getElementById('headSamples').value = Number(next.sampling.headSamples);
       document.getElementById('peakBucketCount').value = Number(next.sampling.peakBucketCount);
       document.getElementById('peakWindowSeconds').value = Number(next.sampling.peakWindowSeconds);
       document.getElementById('peakSamplesPerBucket').value = Number(next.sampling.peakSamplesPerBucket);
       const mode = next.sampling.sampleMode === 'full' ? 'full' : 'balanced';
       const radio = document.querySelector(`input[name="samplingMode"][value="${mode}"]`);
       if (radio) {
           radio.checked = true;
       }
       updateSamplingFieldsVisibility();
       if (modelFieldsAreEmpty(next.model)) {
           setConnectionStatus('未配置', 'idle');
       } else if (next.model.verified) {
           setConnectionStatus('已连通', 'ready');
       } else if (next.model.lastError) {
           setConnectionStatus('连接失败', 'failed');
       } else {
           setConnectionStatus('待保存', 'pending');
       }
   }

   function readCustomApiForm() {
       return {
           model: {
               baseUrl: String(document.getElementById('customApiBaseUrl').value || '').trim(),
               model: String(document.getElementById('customApiModel').value || '').trim(),
               apiKey: String(document.getElementById('customApiKey').value || '').trim(),
               contextWindow: positiveInteger(document.getElementById('customApiContextWindow').value, 128000),
               maxTokens: positiveInteger(document.getElementById('customApiMaxTokens').value, 4000),
               verified: false,
               lastVerifiedAt: '',
               lastError: ''
           },
           sampling: getCurrentSamplingConfig()
       };
   }

   function validateCustomApiModelConfig(modelConfig) {
       if (modelFieldsAreEmpty(modelConfig)) {
           return { ok: true, empty: true };
       }
       if (!modelFieldsAreComplete(modelConfig)) {
           return { ok: false, message: '请完整填写 Base URL、Model 和 API Key' };
       }
       if (!/^https:\/\//i.test(modelConfig.baseUrl)) {
           return { ok: false, message: 'Base URL 需要使用 https:// 开头的完整地址' };
       }
       if (!/\/chat\/completions\/?$/i.test(modelConfig.baseUrl)) {
           return { ok: false, message: 'Base URL 需要填写到 /chat/completions 结束' };
       }
       if (!Number.isFinite(modelConfig.contextWindow) || modelConfig.contextWindow <= 0) {
           return { ok: false, message: 'Context window 需要填写为正整数' };
       }
       if (!Number.isFinite(modelConfig.maxTokens) || modelConfig.maxTokens <= 0) {
           return { ok: false, message: 'Max tokens 需要填写为正整数' };
       }
       return { ok: true, empty: false };
   }

   async function parseMaybeJsonError(response) {
       const contentType = String(response.headers.get('content-type') || '').toLowerCase();
       if (contentType.includes('application/json')) {
           try {
               return await response.json();
           } catch (_error) {
               return null;
           }
       }
       try {
           return { message: await response.text() };
       } catch (_error) {
           return null;
       }
   }

   function humanizeCustomApiError(status, payload, fallbackMessage = '') {
       const rawMessage = String(
           payload?.error?.message ||
           payload?.message ||
           fallbackMessage ||
           ''
       ).trim();
       const normalized = rawMessage.toLowerCase();

       if (normalized.includes('insufficient_quota') || normalized.includes('quota') || normalized.includes('余额') || normalized.includes('credit')) {
           return '接口额度不足或已超出服务商限制';
       }
       if (status === 401) {
           return 'API Key 无效或已失效';
       }
       if (status === 403) {
           return '接口拒绝访问，请检查 API Key、服务商权限或来源限制';
       }
       if (status === 404) {
           return '接口地址不存在，请检查 Base URL 是否填写完整';
       }
       if (status === 408 || status === 504) {
           return '接口响应超时';
       }
       if (status === 429) {
           return '请求过于频繁，或接口额度已受限';
       }
       if (status >= 500) {
           return '服务商接口暂时不可用';
       }
       if (normalized.includes('model') && normalized.includes('not found')) {
           return '模型名称无效或当前接口不支持该模型';
       }
       return rawMessage || '自定义接口调用失败';
   }

   async function testCustomApiConnection(config) {
       const validation = validateCustomApiModelConfig(config);
       if (!validation.ok) {
           throw new Error(validation.message);
       }
       if (validation.empty) {
           return { success: true, empty: true };
       }

       const controller = new AbortController();
       const timeout = window.setTimeout(() => controller.abort(), 20000);
       try {
           const response = await fetch(config.baseUrl, {
               method: 'POST',
               headers: {
                   'Content-Type': 'application/json',
                   'Authorization': `Bearer ${config.apiKey}`
               },
               body: JSON.stringify({
                   model: config.model,
                   messages: [{ role: 'user', content: 'Reply with ok.' }],
                   max_tokens: 8
               }),
               signal: controller.signal
           });
           const payload = await parseMaybeJsonError(response);
           if (!response.ok) {
               throw new Error(humanizeCustomApiError(response.status, payload, `HTTP ${response.status}`));
           }
           if (!payload?.choices?.[0]?.message) {
               throw new Error('接口已响应，但返回结构不是 OpenAI 兼容格式');
           }
           return { success: true, empty: false };
       } catch (error) {
           if (error.name === 'AbortError') {
               throw new Error('连接测试超时，请检查接口地址或网络状态');
           }
           if (error instanceof TypeError) {
               throw new Error('浏览器无法直接访问该接口，可能是跨域限制或网络错误');
           }
           throw error;
       } finally {
           window.clearTimeout(timeout);
       }
   }

   function normalizeResponseContent(content) {
       if (typeof content === 'string') {
           return content;
       }
       if (Array.isArray(content)) {
           return content
               .map(item => {
                   if (typeof item === 'string') {
                       return item;
                   }
                   if (item && typeof item.text === 'string') {
                       return item.text;
                   }
                   return '';
               })
               .join('\n')
               .trim();
       }
       return '';
   }

   function extractBalancedJsonObject(text) {
       const source = String(text || '');
       const start = source.indexOf('{');
       if (start < 0) {
           return null;
       }
       let depth = 0;
       let inString = false;
       let escape = false;
       for (let index = start; index < source.length; index += 1) {
           const char = source[index];
           if (inString) {
               if (escape) {
                   escape = false;
               } else if (char === '\\') {
                   escape = true;
               } else if (char === '"') {
                   inString = false;
               }
               continue;
           }
           if (char === '"') {
               inString = true;
               continue;
           }
           if (char === '{') {
               depth += 1;
           } else if (char === '}') {
               depth -= 1;
               if (depth === 0) {
                   return source.slice(start, index + 1);
               }
           }
       }
       return null;
   }

   function parseJsonLikeContent(content) {
       const raw = normalizeResponseContent(content).trim();
       if (!raw) {
           return null;
       }
       const stripped = raw
           .replace(/```json/gi, '')
           .replace(/```/g, '')
           .trim();
       const tryParse = (source) => {
           try {
               const direct = JSON.parse(source);
               return direct && typeof direct === 'object' ? direct : null;
           } catch (_error) {
               const candidate = extractBalancedJsonObject(source);
               if (!candidate) {
                   return null;
               }
               try {
                   const parsed = JSON.parse(candidate);
                   return parsed && typeof parsed === 'object' ? parsed : null;
               } catch (_secondError) {
                   return null;
               }
           }
       };

       const parsed = tryParse(stripped);
       if (parsed) {
           return parsed;
       }

       const normalized = stripped
           .replace(/[“”]/g, '"')
           .replace(/[‘’]/g, "'")
           .trim();
       if (normalized !== stripped) {
           return tryParse(normalized);
       }
       return null;
   }

   async function callCustomApi(config, prompt) {
       const controller = new AbortController();
       const timeout = window.setTimeout(() => controller.abort(), 240000);
       try {
           const response = await fetch(config.baseUrl, {
               method: 'POST',
               headers: {
                   'Content-Type': 'application/json',
                   'Authorization': `Bearer ${config.apiKey}`
               },
               body: JSON.stringify({
                   model: config.model,
                   messages: [
                       { role: 'system', content: QUOTE_SYSTEM_PROMPT },
                       { role: 'user', content: prompt }
                   ],
                   max_tokens: Number(config.maxTokens || 4000)
               }),
               signal: controller.signal
           });
           const payload = await parseMaybeJsonError(response);
           if (!response.ok) {
               throw new Error(humanizeCustomApiError(response.status, payload, `HTTP ${response.status}`));
           }
           const message = payload?.choices?.[0]?.message || {};
           const content = message.content ?? message.reasoning_content ?? message.reasoning ?? '';
           const parsed = parseJsonLikeContent(content);
           if (!parsed) {
               throw new Error('自定义接口返回结果不是合法 JSON');
           }
           trackOpsEvent('custom_analysis_succeeded');
           return parsed;
       } catch (error) {
           const reported = error.name === 'AbortError'
               ? new Error('自定义接口调用超时')
               : error instanceof TypeError
                   ? new Error('浏览器无法直接访问该接口，可能是跨域限制或网络错误')
                   : error;
           trackShownError('custom_analysis_failed', reported.message);
           throw reported;
       } finally {
           window.clearTimeout(timeout);
       }
   }

   function startProgressTicker(messagePrefix) {
       let elapsed = 0;
       const interval = Math.max(5, Number(ANALYSIS_CONFIG.progress_interval_seconds || 15));
       return window.setInterval(() => {
           elapsed += interval;
           addLog(`${messagePrefix}，已等待 ${elapsed} 秒`);
       }, interval * 1000);
   }

   function stopProgressTicker(timerId) {
       if (timerId) {
           window.clearInterval(timerId);
       }
   }

   async function handleCustomApiSave() {
       const nextConfig = readCustomApiForm();
       const validation = validateCustomApiModelConfig(nextConfig.model);
       if (!validation.ok) {
           setConnectionStatus('连接失败', 'failed');
           throw new Error(validation.message);
       }

       if (!validation.empty) {
           setConnectionStatus('测试中', 'testing');
           try {
               await testCustomApiConnection(nextConfig.model);
               nextConfig.model.verified = true;
               nextConfig.model.lastVerifiedAt = new Date().toISOString();
               nextConfig.model.lastError = '';
               setConnectionStatus('已连通', 'ready');
           } catch (error) {
               nextConfig.model.verified = false;
               nextConfig.model.lastError = error.message;
               saveCustomApiConfigToStorage(nextConfig);
               setConnectionStatus('连接失败', 'failed');
               throw error;
           }
       } else {
           nextConfig.model.verified = false;
           nextConfig.model.lastVerifiedAt = '';
           nextConfig.model.lastError = '';
           setConnectionStatus('未配置', 'idle');
       }

       saveCustomApiConfigToStorage(nextConfig);
   }

   function initCustomApiConfig() {
       savedCustomApiConfig = loadCustomApiConfig();
       populateCustomApiForm(savedCustomApiConfig);

       document.querySelectorAll('input[name="samplingMode"]').forEach(input => {
           input.addEventListener('change', () => {
               updateSamplingFieldsVisibility();
               const nextConfig = readCustomApiForm();
               if (modelFieldsAreEmpty(nextConfig.model)) {
                   setConnectionStatus('未配置', 'idle');
               } else {
                   setConnectionStatus('待保存', 'pending');
               }
           });
       });

       const markPending = () => {
           const nextConfig = readCustomApiForm();
           if (modelFieldsAreEmpty(nextConfig.model)) {
               setConnectionStatus('未配置', 'idle');
           } else {
               setConnectionStatus('待保存', 'pending');
           }
       };

       [
           'customApiBaseUrl',
           'customApiModel',
           'customApiKey',
           'customApiContextWindow',
           'customApiMaxTokens',
           'contentMaxSamples',
           'deepMaxSamples',
           'headSamples',
           'peakBucketCount',
           'peakWindowSeconds',
           'peakSamplesPerBucket'
       ].forEach(id => {
           const input = document.getElementById(id);
           if (input) {
               input.addEventListener('input', markPending);
           }
       });

       document.getElementById('customApiTestBtn').addEventListener('click', async () => {
           const draft = readCustomApiForm();
           try {
               setConnectionStatus('测试中', 'testing');
               const result = await testCustomApiConnection(draft.model);
               setConnectionStatus(result.empty ? '未配置' : '已连通', result.empty ? 'idle' : 'ready');
           } catch (error) {
               setConnectionStatus('连接失败', 'failed');
               alert(`测试失败：${error.message}`);
           }
       });

       document.getElementById('customApiSaveBtn').addEventListener('click', async () => {
           try {
               await handleCustomApiSave();
           } catch (error) {
               alert(`保存失败：${error.message}`);
           }
       });

       document.getElementById('customApiClearBtn').addEventListener('click', () => {
           clearCustomApiConfigFromStorage();
           populateCustomApiForm(savedCustomApiConfig);
       });
   }

			   function resizeChartToContainer(chart) {
			       const element = chart && typeof chart.getDom === 'function' ? chart.getDom() : null;
			       if (!element || element.offsetParent === null) {
			           return;
			       }
			       const width = Math.floor(element.clientWidth || 0);
			       const height = Math.floor(element.clientHeight || 0);
			       if (width > 0 && height > 0) {
			           chart.resize({ width, height });
			       }
			   }

			   function resizeChartsSoon() {
			       requestAnimationFrame(() => {
			           Object.values(charts).forEach(resizeChartToContainer);
			       });
			   }

		   function authHeaders(headers = {}) {
		       const nextHeaders = { ...headers, ...(window.AnalyticsP1?.headers() || {}) };
		       if (CLIENT_REQUEST_TOKEN) {
		           nextHeaders['X-Bili-Danmaku-CSRF'] = CLIENT_REQUEST_TOKEN;
		       }
		       return nextHeaders;
		   }

	   function initCharts() {
       const chartElements = {
           timeDensity: document.getElementById('timeDensityChart'),
           hourDistribution: document.getElementById('hourDistributionChart'),
           dateDensity: document.getElementById('dateDensityChart')
       };

		       const resizeObserver = new ResizeObserver(entries => {
		           entries.forEach(entry => {
		               const chartId = entry.target.id.replace('Chart', '');
		               if (charts[chartId]) {
		                   resizeChartToContainer(charts[chartId]);
	               }
	               if (entry.target.id === 'wordCloudChart') {
	                   scheduleWordCloudRender();
	               }
	           });
	       });

	       // Theme B is dark everywhere; its charts need light axis text and faint grid lines.
	       let chartTheme = null;
	       if (document.documentElement.dataset.theme === 'b') {
	           const axis = {
	               axisLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.16)' } },
	               axisTick: { lineStyle: { color: 'rgba(255, 255, 255, 0.16)' } },
	               axisLabel: { color: '#959ca6' },
	               nameTextStyle: { color: '#959ca6' },
	               splitLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.06)' } }
	           };
	           echarts.registerTheme('danmu-dark', {
	               backgroundColor: 'transparent',
	               textStyle: { color: '#c9cdd3' },
	               categoryAxis: axis,
	               valueAxis: axis,
	               tooltip: {
	                   backgroundColor: '#20242c',
	                   borderColor: 'rgba(255, 255, 255, 0.1)',
	                   textStyle: { color: '#e3e5e8' }
	               }
	           });
	           chartTheme = 'danmu-dark';
	       }

	       Object.entries(chartElements).forEach(([key, element]) => {
	           if (element) {
	               charts[key] = echarts.init(element, chartTheme, {
                   renderer: 'canvas',
                   useDirtyRect: true
               });
	               resizeObserver.observe(element);
	           }
	       });
	       const wordCloudElement = document.getElementById('wordCloudChart');
	       if (wordCloudElement) {
	           resizeObserver.observe(wordCloudElement);
	       }

		       const handleViewportResize = () => {
		           clearTimeout(resizeTimeout);
		           resizeTimeout = setTimeout(() => {
		               Object.values(charts).forEach(resizeChartToContainer);
		               scheduleWordCloudRender();
		           }, 100);
		       };
		       window.addEventListener('resize', handleViewportResize, { passive: true });
		       window.addEventListener('orientationchange', handleViewportResize, { passive: true });
		       if (window.visualViewport) {
		           window.visualViewport.addEventListener('resize', handleViewportResize, { passive: true });
		       }
		   }

	   function scheduleWordCloudRender() {
	       if (!latestWordCloudData) {
	           return;
	       }
	       clearTimeout(wordCloudResizeTimer);
	       wordCloudResizeTimer = setTimeout(() => {
	           const container = document.getElementById('wordCloudChart');
	           if (container && container.offsetParent !== null) {
	               renderWordCloud(latestWordCloudData);
	           }
	       }, 120);
	   }

   function formatClock(seconds) {
       const total = Math.max(0, Math.floor(Number(seconds) || 0));
       const hours = Math.floor(total / 3600);
       const minutes = Math.floor((total % 3600) / 60);
       const secs = String(total % 60).padStart(2, '0');
       return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${secs}` : `${String(minutes).padStart(2, '0')}:${secs}`;
   }

   function densityBinSeconds(data, highlights) {
       const fromServer = Number(highlights?.bin_seconds || 0);
       if (fromServer > 0) {
           return fromServer;
       }
       const last = data.reduce((max, item) => Math.max(max, Number(item.time) || 0), 0);
       return Math.max(3, Math.min(30, Math.round(last / 100) || 3));
   }

   function renderTimeDensity(data, highlights = null) {
       // Per-second counts are too spiky to read; show fixed-width bins and mark the peak windows.
       const binSeconds = densityBinSeconds(data, highlights);
       const bins = new Map();
       let last = 0;
       data.forEach(item => {
           const key = Math.floor((Number(item.time) || 0) / binSeconds) * binSeconds;
           bins.set(key, (bins.get(key) || 0) + (Number(item.count) || 0));
           last = Math.max(last, key);
       });
       const points = [];
       for (let key = 0; key <= last; key += binSeconds) {
           points.push([key, bins.get(key) || 0]);
       }
       const peaks = Array.isArray(highlights?.peaks) ? highlights.peaks : [];
       const english = UI_LANGUAGE === 'en';
       const note = document.getElementById('timeDensityNote');
       if (note) {
           note.textContent = english
               ? `Each point counts danmaku in ${binSeconds}s; pins mark peak moments.`
               : `每个点为 ${binSeconds} 秒内的弹幕数，图钉标出高能时刻。`;
       }
       const binStart = second => Math.floor((Number(second) || 0) / binSeconds) * binSeconds;
       const option = {
           grid: {
               top: '14%',
               right: '5%',
               bottom: '15%',
               left: '10%',
               containLabel: true
           },
           tooltip: {
               trigger: 'axis',
               confine: true,
               formatter: function(params) {
                   const start = params[0].value[0];
                   return `${formatClock(start)}–${formatClock(start + binSeconds)}<br/>${english ? 'Danmaku' : '弹幕数'}：${params[0].value[1]}`;
               }
           },
           xAxis: {
               type: 'value',
               name: '',
               min: 0,
               max: last + binSeconds,
               axisLabel: {
                   formatter: value => formatClock(value)
               }
           },
           yAxis: {
               type: 'value',
               name: english ? 'Danmaku' : '弹幕数量',
               // Headroom so a peak at the top still shows its whole pin.
               max: value => Math.ceil(value.max * 1.25)
           },
           series: [{
               data: points,
               type: 'line',
               smooth: 0.25,
               showSymbol: false,
               color: '#00a1d6',
               lineStyle: { width: 1.5 },
               areaStyle: {
                   color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                       { offset: 0, color: 'rgba(0, 161, 214, 0.30)' },
                       { offset: 1, color: 'rgba(0, 161, 214, 0.02)' }
                   ])
               },
               markPoint: {
                   itemStyle: { color: '#0088b7' },
                   symbol: 'pin',
                   symbolSize: 46,
                   label: { fontSize: 10, fontWeight: 600, formatter: item => item.name },
                   data: peaks.map(peak => ({
                       name: formatClock(peak.start),
                       coord: [binStart(peak.start), bins.get(binStart(peak.start)) || Number(peak.count) || 0]
                   }))
               }
           }]
       };
       charts.timeDensity.setOption(option, true);
       renderStageBar(points, binSeconds, peaks);
   }

   // Theme B: a player-style peak bar under the video card; links jump to the moment on Bilibili.
   function renderStageBar(points, binSeconds, peaks) {
       const bar = document.getElementById('stageBar');
       if (!bar) {
           return;
       }
       if (!points.length) {
           bar.hidden = true;
           return;
       }
       const total = points[points.length - 1][0] + binSeconds;
       const max = Math.max(1, ...points.map(point => point[1]));
       const coords = points.map(([time, count]) => `${(time / total * 1000).toFixed(1)},${(96 - count / max * 90).toFixed(1)}`);
       const area = `M0,96 L${coords.join(' L')} L1000,96 Z`;
       const videoUrl = `https://www.bilibili.com/video/${encodeURIComponent(currentBvid || INITIAL_BVID || '')}`;
       const english = UI_LANGUAGE === 'en';
       bar.innerHTML = `
           <div class="stage-bar-head"><span>${english ? 'Peak bar' : '高能进度条'}</span><span>${english ? 'Click a time to open it on Bilibili' : '点击时间跳到 B 站对应位置'}</span></div>
           <div class="stage-bar-track">
               <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true"><path d="${area}"></path></svg>
               <i class="stage-bar-line"></i>
               ${peaks.map(peak => `<a class="stage-bar-pin" style="left:${(Number(peak.start) / total * 100).toFixed(2)}%" href="${videoUrl}?t=${Number(peak.start) || 0}" target="_blank" rel="noopener noreferrer"><b>${formatClock(peak.start)}</b></a>`).join('')}
           </div>
           <div class="stage-bar-axis"><span>00:00</span><span>${formatClock(total / 2)}</span><span>${formatClock(total)}</span></div>`;
       bar.hidden = false;
   }

   document.addEventListener('click', event => {
       const example = event.target.closest('[data-example-bvid]');
       if (!example) {
           return;
       }
       const input = document.getElementById('bvid');
       if (input) {
           input.value = example.dataset.exampleBvid;
           downloadDanmaku({ source: 'example' });
       }
   });

   function videoDurationSeconds(videoInfo, timeDensity) {
       const direct = Number(videoInfo?.duration_seconds || 0);
       if (direct > 0) {
           return direct;
       }
       const parts = String(videoInfo?.duration || '').split(':').map(Number).filter(Number.isFinite);
       const parsed = parts.reduce((total, part) => total * 60 + part, 0);
       if (parsed > 0) {
           return parsed;
       }
       return timeDensity.reduce((max, item) => Math.max(max, Number(item.time) || 0), 0) + 1;
   }

   // Reports saved before the server computed highlights still carry per-second density;
   // derive the peaks the same way the server does (danmaku_backend/analysis/signals.py).
   function deriveHighlights(timeDensity, videoInfo) {
       if (!Array.isArray(timeDensity) || !timeDensity.length) {
           return null;
       }
       const duration = videoDurationSeconds(videoInfo, timeDensity);
       // Python's round chooses the even neighbour at half-bin durations.
       const floor = Math.floor(duration / 100);
       const rounded = duration % 100 === 50 && floor % 2 === 0 ? floor : Math.round(duration / 100);
       const width = Math.max(3, Math.min(30, rounded));
       const bins = new Map();
       let fetched = 0;
       timeDensity.forEach(item => {
           const index = Math.floor((Number(item.time) || 0) / width);
           const count = Number(item.count) || 0;
           bins.set(index, (bins.get(index) || 0) + count);
           fetched += count;
       });
       const binCount = Math.max(Math.floor(duration / width) + 1, Math.max(...bins.keys()) + 1);
       const values = Array.from({ length: binCount }, (_, index) => bins.get(index) || 0);
       const sorted = values.slice().sort((a, b) => a - b);
       const middle = Math.floor(sorted.length / 2);
       const median = sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
       const threshold = Math.max(3, median * 2);
       const candidates = values
           .map((value, index) => ({ value, index }))
           .filter(item => item.value >= threshold)
           .sort((a, b) => b.value - a.value || a.index - b.index);
       const chosen = [];
       candidates.forEach(item => {
           if (chosen.length < 6 && chosen.every(other => Math.abs(item.index - other.index) > 2)) {
               chosen.push(item);
           }
       });
       const peaks = chosen.sort((a, b) => a.index - b.index).map(item => {
           const start = item.index * width;
           let ratio = null;
           if (median) {
               const value = item.value / median;
               // The only binary floats exactly halfway between tenths end in .25 or .75.
               const lower = Math.floor(value * 10);
               ratio = Number.isInteger(value * 4) && !Number.isInteger(value * 2)
                   ? (lower + lower % 2) / 10 : Number(value.toFixed(1));
           }
           return {
               start,
               end: start + width,
               label: `${formatClock(start)}–${formatClock(start + width)}`,
               count: item.value,
               ratio,
               samples: []
           };
       });
       return {
           peaks,
           repeated: [],
           derived: true,
           coverage: { fetched, total: Number(videoInfo?.danmaku_count || 0) },
           bin_seconds: width
       };
   }

   function renderHighlights(highlights, bvid, totalCount) {
       const panel = document.getElementById('highlightsPanel');
       if (!panel) {
           return;
       }
       const peaks = Array.isArray(highlights?.peaks) ? highlights.peaks : [];
       const repeated = Array.isArray(highlights?.repeated) ? highlights.repeated : [];
       if (!highlights || (!peaks.length && !repeated.length && !highlights.derived)) {
           panel.hidden = true;
           return;
       }
       const english = UI_LANGUAGE === 'en';
       const coverage = highlights.coverage || {};
       const fetched = Number(coverage.fetched || 0);
       const total = Number(coverage.total || totalCount || 0);
       const note = document.getElementById('coverageNote');
       if (note) {
           if (fetched && total && fetched < total) {
               const percent = Math.max(1, Math.round(fetched / total * 100));
               note.textContent = english
                   ? `Based on ${fetched.toLocaleString()} fetched danmaku, about ${percent}% of ${total.toLocaleString()} in total (Bilibili only returns the current pool).`
                   : `基于本次获取的 ${fetched.toLocaleString()} 条弹幕，约占视频累计 ${total.toLocaleString()} 条的 ${percent}%（B站只返回当前弹幕池）。`;
           } else {
               note.textContent = english ? `Based on ${fetched.toLocaleString()} danmaku.` : `基于本次获取的 ${fetched.toLocaleString()} 条弹幕。`;
           }
       }
       const videoUrl = `https://www.bilibili.com/video/${encodeURIComponent(bvid || '')}`;
       document.getElementById('momentList').innerHTML = peaks.length ? peaks.map(peak => {
           const ratio = peak.ratio ? (english ? ` · ${peak.ratio}× median` : ` · 中位密度 ${peak.ratio} 倍`) : '';
           const samples = (Array.isArray(peak.samples) ? peak.samples : []).map(escapeHTML).join(' / ');
           return `<li>
               <a class="moment-time" href="${videoUrl}?t=${Number(peak.start) || 0}" target="_blank" rel="noopener noreferrer">${escapeHTML(peak.label || formatClock(peak.start))}</a>
               <span class="moment-meta">${Number(peak.count) || 0} ${english ? 'danmaku' : '条'}${ratio}</span>
               <span class="moment-samples">${samples}</span>
           </li>`;
       }).join('') : `<li class="highlights-empty">${english ? 'No clear peak in this video.' : '弹幕分布较均匀，没有明显高峰。'}</li>`;
       document.getElementById('phraseList').innerHTML = repeated.length ? repeated.map(item => `<li>
               <span class="phrase-text">${escapeHTML(item.text)}</span>
               <span class="phrase-meta"><strong>×${Number(item.count) || 0}</strong> · ${english ? 'first' : '首次'} ${formatClock(item.first_time)}</span>
           </li>`).join('') : highlights.derived
               ? `<li class="highlights-empty">${english ? 'This report was saved before repeated danmaku were recorded. Parse again to see them.' : '这份报告保存于旧版本，没有记录刷屏弹幕；点击上方重新解析即可看到。'}</li>`
               : `<li class="highlights-empty">${english ? 'No repeated danmaku.' : '没有重复出现 3 次以上的弹幕。'}</li>`;
       panel.hidden = false;
   }

		   function renderHourDistribution(data) {
	       const compactAxis = window.matchMedia('(max-width: 640px)').matches;
	       const option = {
           grid: {
               top: '10%',
               right: '5%',
               bottom: '15%',
               left: '10%',
               containLabel: true
           },
           tooltip: {
               trigger: 'axis',
               confine: true,
               formatter: '{b}时<br/>弹幕数：{c}'
           },
	           xAxis: {
	               type: 'category',
	               data: data.map(item => item.hour),
	               name: '',
	               axisLabel: {
	                   interval: compactAxis ? 3 : 0,
	                   hideOverlap: true
	               }
	           },
           yAxis: {
               type: 'value',
               name: '弹幕数量'
           },
           series: [{
               data: data.map(item => item.count),
               type: 'bar',
               color: '#00a1d6'
           }]
       };
       charts.hourDistribution.setOption(option);
   }

	   function renderWordCloud(data) {
	       latestWordCloudData = data;
	       const container = document.getElementById('wordCloudChart');
	       const summary = document.getElementById('wordCloudSummary');
	       const width = container.clientWidth || 320;
	       const height = container.clientHeight || 260;
	       const topWords = data.slice(0, 8).map(item => `${item.text} ${item.value}次`).join('，');
	       container.setAttribute('aria-label', `弹幕高频词：${topWords}`);
	       if (summary) {
	           summary.textContent = '';
	       }

       d3.select('#wordCloudChart').html('');
       const root = d3.select('#wordCloudChart');
       const tooltip = root.append('div')
           .attr('class', 'word-cloud-tooltip')
           .style('opacity', 0);

       const svg = root
           .append('svg')
           .attr('width', width)
           .attr('height', height)
           .append('g')
           .attr('transform', `translate(${width/2},${height/2})`);

       const fontSize = d3.scalePow()
           .exponent(0.5)
           .domain([d3.min(data, d => d.value), d3.max(data, d => d.value)])
           .range([14, 50]);

       const words = data.map(d => ({
           text: d.text,
           size: fontSize(d.value),
           value: d.value
       }));

       d3.layout.cloud()
           .size([width, height])
           .words(words)
           .padding(1)
           .rotate(0)
           .spiral('archimedean')
          .fontSize(d => d.size)
           .font('"PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif')
           .random(() => 0.5)
           .on('end', draw)
           .start();

       function draw(words) {
           const text = svg.selectAll('text')
               .data(words)
               .enter()
               .append('text')
               .style('font-family', '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif')
               .style('fill', '#00a1d6')
               .attr('text-anchor', 'middle')
               .attr('transform', d => `translate(${d.x},${d.y})`)
               .style('font-size', d => `${d.size}px`)
               .text(d => d.text)
               .style('cursor', 'pointer');

           function updateTooltipPosition() {
               const event = d3.event;
               if (!event) {
                   return;
               }
               const rect = container.getBoundingClientRect();
               const left = Math.min(Math.max(event.clientX - rect.left + 12, 8), width - 96);
               const top = Math.max(event.clientY - rect.top - 14, 12);
               tooltip
                   .style('left', `${left}px`)
                   .style('top', `${top}px`)
                   .style('transform', 'translateY(-100%)');
           }

           text.on('mouseover', function(d) {
               d3.select(this)
                   .transition()
                   .duration(200)
                   .style('font-size', d => `${d.size * 1.2}px`);
               tooltip
                   .html(`<span>${escapeHTML(d.text)}</span><strong>${escapeHTML(d.value)} 次</strong>`)
                   .style('opacity', 1);
               updateTooltipPosition();
           })
           .on('mousemove', function() {
               updateTooltipPosition();
           })
           .on('mouseout', function() {
               d3.select(this)
                   .transition()
                   .duration(200)
                   .style('font-size', d => `${d.size}px`);

               tooltip.style('opacity', 0);
           });
       }
   }
   
// 按周分组（从视频发布日期开始每7天为一周）
function groupByWeek(data, publishDate) {
    const groupedData = {};
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    
    // 使用视频发布日期作为第一周的起始日期
    const firstDay = new Date(publishDate);
    firstDay.setHours(0, 0, 0, 0);

    data.forEach(item => {
        const date = new Date(item.send_time);
        // 计算与发布日期的天数差，用于确定是第几周
        const dayDiff = Math.floor((date - firstDay) / (24 * 60 * 60 * 1000));
        const weekIndex = Math.floor(dayDiff / 7);
        
        // 计算本周的起止时间
        const weekStart = new Date(firstDay);
        weekStart.setDate(firstDay.getDate() + weekIndex * 7);
        const weekEnd = new Date(weekStart);
        weekEnd.setDate(weekStart.getDate() + 6);
        
        // 检查是否是正在进行的周（今天所在的周）
        const isCurrentWeek = today >= weekStart && today <= weekEnd;
        
        let weekKey = isCurrentWeek ? '本周' : `第${weekIndex + 1}周`;
        let weekRange = `${formatDate(weekStart)} 至 ${formatDate(weekEnd)}`;
        
        if (!groupedData[weekKey]) {
            groupedData[weekKey] = {
                count: 0,
                weekStart: weekStart,
                weekRange: weekRange
            };
        }
        groupedData[weekKey].count += 1;
    });

    return Object.entries(groupedData)
        .map(([weekKey, data]) => ({
            timeLabel: data.weekRange,
            displayLabel: weekKey,
            count: data.count,
            weekStart: data.weekStart
        }))
        .sort((a, b) => a.weekStart - b.weekStart);
}

// 按天分组
function groupByDay(data) {
    const groupedData = {};
    data.forEach(item => {
        const date = item.send_time.split(' ')[0];
        groupedData[date] = (groupedData[date] || 0) + 1;
    });
    
    return Object.entries(groupedData)
        .map(([date, count]) => ({
            timeLabel: date,
            count: count
        }))
        .sort((a, b) => a.timeLabel.localeCompare(b.timeLabel));
}

// 按月分组
function groupByMonth(data) {
    const groupedData = {};
    data.forEach(item => {
        const date = new Date(item.send_time);
        const monthLabel = `${date.getFullYear()}-${(date.getMonth() + 1).toString().padStart(2, '0')}`;
        groupedData[monthLabel] = (groupedData[monthLabel] || 0) + 1;
    });

    return Object.entries(groupedData)
        .map(([month, count]) => ({
            timeLabel: `${month}-01`, // 添加日期以便于排序和格式化
            count: count
        }))
        .sort((a, b) => a.timeLabel.localeCompare(b.timeLabel));
}

// 日期格式化辅助函数
function formatDate(date) {
    return `${date.getFullYear()}-${(date.getMonth() + 1).toString().padStart(2, '0')}-${date.getDate().toString().padStart(2, '0')}`;
}

   function downloadDanmaku(options = {}) {
       if (options && options.source) {
           trackOpsEvent('parse_danmaku_click', { source: options.source });
       }
       const input = document.getElementById('bvid').value.trim();
       const bvPattern = /BV[a-zA-Z0-9]+/;
       const match = input.match(bvPattern);
       
       if (!match) {
           const result = document.getElementById('result');
           result.className = 'result error';
           result.style.display = 'block';
           result.textContent = '请输入有效的BV号或视频链接';
           trackShownError('error_parse_shown', 'invalid BV号');
           return;
       }
       
       const bvid = match[0];

       if (!IS_RESULT_PAGE) {
           window.location.href = `/result?bvid=${encodeURIComponent(bvid)}`;
           return;
       }
       
       const btn = document.getElementById('downloadBtn');
       const result = document.getElementById('result');
       const loading = document.getElementById('loading');
	       const analysisContainer = document.getElementById('analysisContainer');
       const preserveReport = shouldPreserveCurrentReport(bvid);
       resetForFreshResult(bvid, { preserveReport });
       document.getElementById('uploadStatus').textContent = '';
       document.getElementById('deepAnalysisBtn').disabled = true;
       setCommentUploadStatus(null);
       updateFullUploadStatus();
	       
	       btn.disabled = true;
	       result.style.display = 'none';
	       loading.style.display = 'block';
	       analysisContainer.style.display = 'none';
	       analysisContainer.setAttribute('aria-busy', 'true');
       
       const formData = new FormData();
       formData.append('bvid', bvid);
       window.AnalyticsP1?.newAttempt();
       
	       fetch('/download', {
	           method: 'POST',
	           headers: authHeaders(),
	           body: formData
	       })
       .then(response => readJsonResponse(response, '弹幕获取失败，请稍后重试'))
       .then(data => {
           result.style.display = 'block';
		           if (data.success) {
		               currentBvid = processedBvid;
		               currentAnalysisId = data[ANALYSIS_ID_FIELD] || '';
                   renderLiveDownloadResult(data);
	               analysisContainer.focus({ preventScroll: true });
	           } else {
               result.className = 'result error';
               result.textContent = data.message;
               trackShownError('error_parse_shown', data.message);
           }
       })
       .catch(error => {
           result.style.display = 'block';
           result.className = 'result error';
           result.textContent = '下载失败：' + error.message;
           trackShownError('error_parse_shown', error.message);
       })
	       .finally(() => {
	           btn.disabled = false;
	           loading.style.display = 'none';
	           analysisContainer.setAttribute('aria-busy', 'false');
	       });
   }

	   function formatNumber(num) {
	       if (num >= 10000) {
	           return (num / 10000).toFixed(1) + '万';
	       }
	       return num.toLocaleString();
	   }

	   function openLogStream(jobId = '') {
	       if (eventSource) {
	           eventSource.close();
	       }
	       const url = jobId ? `/logs?job_id=${encodeURIComponent(jobId)}` : '/logs';
	       eventSource = new EventSource(url);
	       eventSource.onmessage = function(event) {
	           const log = JSON.parse(event.data);
	           addLog(log.message, log.type);
	       };
	   }

	   function closeLogStream() {
	       if (eventSource) {
	           eventSource.close();
	           eventSource = null;
	       }
	   }

	   function sleep(ms) {
	       return new Promise(resolve => setTimeout(resolve, ms));
	   }

	   async function readJsonResponse(response, fallbackMessage = '服务器响应异常，请稍后重试') {
	       const contentType = String(response.headers.get('content-type') || '').toLowerCase();
	       if (!contentType.includes('application/json')) {
	           await response.text();
	           throw new Error(fallbackMessage);
	       }
	       return response.json();
	   }

	   async function waitForJob(jobId) {
	       let transientFailures = 0;
	       while (true) {
	           try {
	               const response = await fetch(`/api/v2/jobs/${encodeURIComponent(jobId)}`, {
	                   cache: 'no-store'
	               });
	               const payload = await readJsonResponse(response, '任务状态获取失败，请稍后重试');
	               transientFailures = 0;
	               if (!payload.success) {
	                   throw new Error(payload.error?.message || '任务状态获取失败');
	               }
	               const job = payload.data;
	               if (job.status === 'succeeded') {
	                   return window.AnalyticsP1?.enabled ? { ...job.result, _analytics_task_id: jobId } : job.result;
	               }
	               if (job.status === 'failed') {
	                   const terminalError = new Error(job.error?.message || '任务执行失败');
	                   terminalError.isTerminalJobError = true;
	                   throw terminalError;
	               }
	           } catch (error) {
	               if (error && error.isTerminalJobError) {
	                   throw error;
	               }
	               transientFailures += 1;
	               if (transientFailures >= 20) {
	                   throw error;
	               }
	           }
	           await sleep(1500);
	       }
	   }

   function renderContentMoments(items) {
       const values = (Array.isArray(items) ? items : []).filter(item => item && (item.time || item.event));
       if (!values.length) {
           return '';
       }
       return `
           <div class="result-section">
               <div class="result-section-title">关键时刻</div>
               <ul class="suggestions-list">
                   ${values.map(item => `
                       <li class="suggestion-item">
                           <span class="suggestion-item-content"><strong>${escapeHTML(item.time || '')}</strong> ${renderMarkdownInline(item.event || '')}${item.evidence ? `<br><small>${renderMarkdownInline(item.evidence)}</small>` : ''}</span>
                       </li>`).join('')}
               </ul>
           </div>`;
   }

	   function renderContentAnalysisCard(card, data) {
       queueMicrotask(() => window.AnalyticsP1?.observeResult(card, data._analytics_task_id || '', currentAnalysisId));
	       const analysisContent = card.querySelector('.analysis-content');
	       card.querySelector('.analysis-loading').style.display = 'none';
	       analysisContent.style.display = 'block';
	       const analysis = data.analysis || {};
           currentContentAnalysis = analysis;
	       
	       analysisContent.innerHTML = `
		           <div class="result-section">
		               <div class="result-section-title">内容概览</div>
		               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.content_summary)}</div>
		           </div>
		           
		           <div class="result-section">
		               <div class="result-section-title">观众态度</div>
		               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.audience_response)}</div>
		           </div>
		           
		           <div class="result-section">
		               <div class="result-section-title">互动特征</div>
		               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.interaction_patterns)}</div>
		           </div>
		           
		           ${renderContentMoments(analysis.key_moments)}

		           <div class="result-section">
		               <div class="result-section-title">热点话题</div>
		               <div class="hot-topics-list">
		                   ${renderTopicTags(analysis.hot_topics)}
		               </div>
		           </div>
	           
		           <div class="result-section">
		               <div class="result-section-title">常见反馈</div>
		               <ul class="suggestions-list">
		                   ${renderSuggestionItems(analysis.suggestions)}
		               </ul>
		           </div>
	                   ${shareReportPanelMarkup('content')}
		       `;
           ensureShareReportPanel(analysisContent, 'content');
           refreshSharePanels();
		   }

   function renderDeepAnalysisCard(card, data) {
       queueMicrotask(() => window.AnalyticsP1?.observeResult(card, data._analytics_task_id || '', currentAnalysisId));
	       const analysisContent = card.querySelector('.analysis-content');
	       card.querySelector('.analysis-loading').style.display = 'none';
	       analysisContent.style.display = 'block';
	       const analysis = data.analysis || {};
           currentDeepAnalysis = analysis;
	       
	       analysisContent.innerHTML = `
			           <div class="result-section">
			               <div class="result-section-title">视频结构</div>
			               <div class="analysis-subsection">
			                   <div class="analysis-subsection-title">时间线</div>
			                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.structure_time)}</div>
			               </div>
			               <div class="analysis-subsection">
			                   <div class="analysis-subsection-title">结构分析</div>
			                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.structure_analysis)}</div>
			               </div>
		           </div>
		           
		           <div class="result-section">
		               <div class="result-section-title">内容价值</div>
		               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.commercial_value)}</div>
		           </div>

		           <div class="result-section">
		               <div class="result-section-title">创意亮点</div>
		               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.creative_highlights)}</div>
		           </div>

		           <div class="result-section">
		               <div class="result-section-title">关键时刻</div>
		               <div class="hot-topics-list">
		                   ${renderTopicTags(analysis.key_moments)}
		               </div>
		           </div>

			           <div class="result-section">
			               <div class="result-section-title">观众反馈</div>
			               <div class="analysis-subsection">
			                   <div class="analysis-subsection-title">情绪反应</div>
			                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.emotional_response)}</div>
			               </div>
			               <div class="analysis-subsection">
			                   <div class="analysis-subsection-title">关注重点</div>
			                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.focus_points)}</div>
			               </div>
		           </div>

		           <div class="result-section">
		               <div class="result-section-title">内容建议</div>
		               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.strategy)}</div>
		           </div>

			           <div class="result-section">
			               <div class="result-section-title">传播表现</div>
			               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.communication)}</div>
			           </div>
	                   ${shareReportPanelMarkup('deep')}`;
           ensureShareReportPanel(analysisContent, 'deep');
           refreshSharePanels();
		   }

   function setInlineUploadStatus(elementId, message = '', state = 'idle') {
       const status = document.getElementById(elementId);
       if (!status) {
           return;
       }
       const colorMap = {
           idle: 'var(--muted)',
           pending: 'var(--muted)',
           success: 'var(--muted)',
           error: '#f56c6c'
       };
       status.textContent = message;
       status.style.setProperty('color', colorMap[state] || colorMap.idle, 'important');
   }

   function setCommentUploadStatus(summary) {
       const button = document.getElementById('commentAnalysisBtn');
       if (!button) {
           return;
       }
       if (!summary) {
           button.disabled = true;
           currentCommentUploadReady = false;
           setInlineUploadStatus('commentUploadStatus', '');
           return;
       }
       button.disabled = false;
       currentCommentUploadReady = true;
       setInlineUploadStatus('commentUploadStatus', '上传成功', 'success');
   }

   function updateFullUploadStatus() {
       const button = document.getElementById('fullAnalysisBtn');
       const hasSubtitle = Boolean(currentFullSubtitleReady);
       const hasComment = Boolean(currentFullCommentReady);
       if (button) {
           button.disabled = !(hasSubtitle && hasComment);
       }
       if (hasSubtitle && hasComment) {
           setInlineUploadStatus('fullUploadStatus', '字幕和评论上传成功', 'success');
       } else if (hasSubtitle) {
           setInlineUploadStatus('fullUploadStatus', '字幕上传成功，等待评论 JSON', 'pending');
       } else if (hasComment) {
           setInlineUploadStatus('fullUploadStatus', '评论 JSON 上传成功，等待字幕文件', 'pending');
       } else {
           setInlineUploadStatus('fullUploadStatus', '');
       }
   }

   function stripLeadingAnalysisLabel(value, labels) {
       let text = String(value ?? '').trim();
       if (!text) {
           return '';
       }
       labels.forEach(label => {
           const escaped = String(label).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
           text = text.replace(new RegExp(`^${escaped}\\s*[：:]\\s*`), '').trim();
       });
       return text;
   }

   function cleanCommentList(items, labels) {
       return Array.isArray(items)
           ? items.map(item => stripLeadingAnalysisLabel(item, labels)).filter(Boolean)
           : [];
   }

   function renderCommentBlock(value, labels) {
       return renderMarkdownBlock(stripLeadingAnalysisLabel(value, labels));
   }

   function renderFeedbackDifferences(items, fallbackText) {
       const values = Array.isArray(items) ? items.filter(item => item && typeof item === 'object') : [];
       if (!values.length) {
           return `<div class="result-section-body markdown-content">${renderCommentBlock(fallbackText, ['分歧与风险', '反馈差异'])}</div>`;
       }
       return `
           <ul class="suggestions-list">
               ${values.map(item => {
                   const topic = stripLeadingAnalysisLabel(item.topic, ['议题']) || '差异议题';
                   const danmakuView = stripLeadingAnalysisLabel(item.danmaku_view ?? item.danmaku ?? item.danmaku_signal, ['弹幕侧', '弹幕']);
                   const commentView = stripLeadingAnalysisLabel(item.comment_view ?? item.comment ?? item.comment_signal, ['评论侧', '评论']);
                   const difference = stripLeadingAnalysisLabel(item.difference ?? item.insight ?? item.summary, ['差异判断', '差异']);
                   return `
                       <li class="suggestion-item">
                           <span class="suggestion-item-content">
                               <strong>${escapeHTML(topic)}</strong><br>
                               <span class="analysis-subtitle">弹幕侧</span> ${renderMarkdownInline(danmakuView || '暂无明确弹幕侧信号')}<br>
                               <span class="analysis-subtitle">评论侧</span> ${renderMarkdownInline(commentView || '暂无明确评论侧信号')}<br>
                               <span class="analysis-subtitle">差异判断</span> ${renderMarkdownInline(difference || '暂无明确差异判断')}
                           </span>
                       </li>
                   `;
               }).join('')}
           </ul>
       `;
   }

   function renderRiskPointItems(items) {
       const values = Array.isArray(items) ? items.filter(Boolean) : [];
       if (!values.length) {
           return '<li class="suggestion-item"><span class="suggestion-item-content">暂无风险点</span></li>';
       }
       return values.map(item => {
           if (item && typeof item === 'object') {
               const risk = stripLeadingAnalysisLabel(item.risk ?? item.title ?? item.point, ['风险点', '风险']);
               const basis = stripLeadingAnalysisLabel(item.basis ?? item.evidence, ['依据', '证据']);
               const impact = stripLeadingAnalysisLabel(item.impact ?? item.why_it_matters, ['影响', '重要性']);
               return `
                   <li class="suggestion-item">
                       <span class="suggestion-item-content">
                           <strong>${renderMarkdownInline(risk || '未命名风险')}</strong>
                           ${basis ? `<br><span class="analysis-subtitle">依据</span> ${renderMarkdownInline(basis)}` : ''}
                           ${impact ? `<br><span class="analysis-subtitle">影响</span> ${renderMarkdownInline(impact)}` : ''}
                       </span>
                   </li>
               `;
           }
           return `
               <li class="suggestion-item">
                   <span class="suggestion-item-content">${renderMarkdownInline(stripLeadingAnalysisLabel(item, ['风险点', '争议点', '风险']))}</span>
               </li>
           `;
       }).join('');
   }

   function normalizeCommentJointAnalysis(rawAnalysis) {
       const source = rawAnalysis && typeof rawAnalysis === 'object' ? rawAnalysis : {};
       const hasSingleDifferenceShape = Boolean(
           source.topic || source.danmaku_view || source.comment_view || source.difference
       );
       const feedbackDifferences = Array.isArray(source.feedback_differences)
           ? source.feedback_differences
           : source.feedback_differences && typeof source.feedback_differences === 'object'
               ? [source.feedback_differences]
               : hasSingleDifferenceShape
                   ? [{
                       topic: source.topic,
                       danmaku_view: source.danmaku_view,
                       comment_view: source.comment_view,
                       difference: source.difference
                   }]
                   : [];
       return {
           ...source,
           overall_insight: source.overall_insight ?? source.overall_user_feedback ?? (hasSingleDifferenceShape ? source.difference : ''),
           danmaku_reaction: source.danmaku_reaction ?? (hasSingleDifferenceShape ? source.danmaku_view : ''),
           comment_feedback: source.comment_feedback ?? source.comment_discussion ?? (hasSingleDifferenceShape ? source.comment_view : ''),
           shared_topics: Array.isArray(source.shared_topics)
               ? source.shared_topics
               : hasSingleDifferenceShape && source.topic
                   ? [source.topic]
                   : [],
           feedback_differences: feedbackDifferences,
           differences_and_risks: source.differences_and_risks ?? source.differences ?? (hasSingleDifferenceShape ? source.difference : ''),
           risk_points: Array.isArray(source.risk_points)
               ? source.risk_points
               : Array.isArray(source.controversy_points)
                   ? source.controversy_points
                   : [],
           analysis_suggestions: Array.isArray(source.analysis_suggestions)
               ? source.analysis_suggestions
               : Array.isArray(source.operation_suggestions)
                   ? source.operation_suggestions
                   : []
       };
   }

   function hasCommentText(value, labels = []) {
       return Boolean(stripLeadingAnalysisLabel(value, labels).trim());
   }

   function optionalCommentTextSection(title, value, labels) {
       if (!hasCommentText(value, labels)) {
           return '';
       }
       return `
           <div class="result-section">
               <div class="result-section-title">${escapeHTML(title)}</div>
               <div class="result-section-body markdown-content">${renderCommentBlock(value, labels)}</div>
           </div>
       `;
   }

   function optionalCommentTopicSection(items) {
       const values = cleanCommentList(items, ['共识主题']);
       if (!values.length) {
           return '';
       }
       return `
           <div class="result-section">
               <div class="result-section-title">共识主题</div>
               <div class="hot-topics-list">${renderTopicTags(values)}</div>
           </div>
       `;
   }

   function optionalRiskSubsection(items) {
       const values = Array.isArray(items) ? items.filter(Boolean) : [];
       if (!values.length) {
           return '';
       }
	       return `
	           <div class="analysis-subsection">
	               <div class="analysis-subsection-title">风险点</div>
	               <ul class="suggestions-list">${renderRiskPointItems(values)}</ul>
	           </div>
	       `;
   }

   function optionalSuggestionsSection(items) {
       const values = cleanCommentList(items, ['分析建议', '可用建议']);
       if (!values.length) {
           return '';
       }
       return `
           <div class="result-section">
               <div class="result-section-title">分析建议</div>
               <ul class="suggestions-list">${renderSuggestionItems(values)}</ul>
           </div>
       `;
   }

   function renderCommentJointAnalysisCard(card, data) {
       queueMicrotask(() => window.AnalyticsP1?.observeResult(card, data._analytics_task_id || '', currentAnalysisId));
       const analysisContent = card.querySelector('.analysis-content');
       card.querySelector('.analysis-loading').style.display = 'none';
       analysisContent.style.display = 'block';
       const analysis = normalizeCommentJointAnalysis(data.analysis || {});
       currentCommentJointAnalysis = analysis;

       const feedbackDifferences = analysis.feedback_differences;
       const riskPoints = analysis.risk_points;
       const analysisSuggestions = analysis.analysis_suggestions;
       const differenceHtml = feedbackDifferences.length || hasCommentText(analysis.differences_and_risks, ['分歧与风险', '反馈差异'])
           ? `
	               <div class="result-section">
	                   <div class="result-section-title">分歧与风险</div>
	                   <div class="analysis-subsection">
	                       <div class="analysis-subsection-title">反馈差异</div>
	                       ${renderFeedbackDifferences(feedbackDifferences, analysis.differences_and_risks)}
	                   </div>
                   ${optionalRiskSubsection(riskPoints)}
               </div>
           `
           : '';

       analysisContent.innerHTML = `
           ${optionalCommentTextSection('综合洞察', analysis.overall_insight, ['综合洞察', '综合结论'])}
           ${optionalCommentTextSection('弹幕反应', analysis.danmaku_reaction, ['弹幕反应'])}
           ${optionalCommentTextSection('评论反馈', analysis.comment_feedback, ['评论反馈'])}
           ${optionalCommentTopicSection(analysis.shared_topics)}
           ${differenceHtml}
           ${optionalSuggestionsSection(analysisSuggestions)}
           ${shareReportPanelMarkup('comment')}
       `;
       ensureShareReportPanel(analysisContent, 'comment');
       refreshSharePanels();
   }

   function normalizeFullComprehensiveAnalysis(rawAnalysis) {
       const source = rawAnalysis && typeof rawAnalysis === 'object' ? rawAnalysis : {};
       const contentExpansion = source.content_expansion || source.content_expression || {};
       const userFeedback = source.user_feedback || source.feedback_alignment || {};
       const riskBlock = source.differences_and_risks || source.risks || {};
       const optimization = source.optimization_directions || source.suggestions || {};
       return {
           ...source,
           full_overview: source.full_overview ?? source.overall_insight ?? '',
           content_expansion: {
               mainline: contentExpansion.mainline ?? contentExpansion.main_line ?? source.mainline ?? source.main_line ?? '',
               rhythm: contentExpansion.rhythm ?? contentExpansion.rhythm_turning ?? source.rhythm ?? source.rhythm_turning ?? ''
           },
           key_moments: Array.isArray(source.key_moments) ? source.key_moments : [],
           user_feedback: {
               shared_topics: Array.isArray(userFeedback.shared_topics) ? userFeedback.shared_topics : [],
               difference_signals: Array.isArray(userFeedback.difference_signals)
                   ? userFeedback.difference_signals
                   : Array.isArray(userFeedback.differences)
                       ? userFeedback.differences
                       : []
           },
           differences_and_risks: {
               feedback_difference: riskBlock.feedback_difference ?? riskBlock.difference_summary ?? '',
               risk_points: Array.isArray(riskBlock.risk_points) ? riskBlock.risk_points : []
           },
           optimization_directions: {
               review: Array.isArray(optimization.review) ? optimization.review : [],
               topics: Array.isArray(optimization.topics) ? optimization.topics : [],
               editing: Array.isArray(optimization.editing) ? optimization.editing : []
           }
       };
   }

   function renderFullMomentItems(items) {
       const values = Array.isArray(items) ? items.filter(Boolean) : [];
       if (!values.length) {
           return '<li class="suggestion-item"><span class="suggestion-item-content">暂无关键时刻</span></li>';
       }
       return values.map(item => `
           <li class="suggestion-item">
               <span class="suggestion-item-content">
                   <strong>${escapeHTML(item.time || '关键时刻')} ${escapeHTML(item.title || '')}</strong>
                   ${item.content ? `<br><span class="analysis-subtitle">内容</span> ${renderMarkdownInline(item.content)}` : ''}
                   ${item.danmaku ? `<br><span class="analysis-subtitle">弹幕</span> ${renderMarkdownInline(item.danmaku)}` : ''}
                   ${item.comment ? `<br><span class="analysis-subtitle">评论</span> ${renderMarkdownInline(item.comment)}` : ''}
                   ${item.judgement ? `<br><span class="analysis-subtitle">判断</span> ${renderMarkdownInline(item.judgement)}` : ''}
               </span>
           </li>
       `).join('');
   }

   function renderFullDifferenceItems(items) {
       const values = Array.isArray(items) ? items.filter(Boolean) : [];
       if (!values.length) {
           return '<li class="suggestion-item"><span class="suggestion-item-content">暂无用户反馈</span></li>';
       }
       return values.map(item => `
           <li class="suggestion-item">
               <span class="suggestion-item-content">
                   <strong>${escapeHTML(item.title || '用户反馈')}</strong>
                   ${item.finding ? `<br>${renderMarkdownInline(item.finding)}` : ''}
                   ${item.value ? `<br><span class="analysis-subtitle">价值</span> ${renderMarkdownInline(item.value)}` : ''}
               </span>
           </li>
       `).join('');
   }

   function renderFullRiskItems(items) {
       const values = Array.isArray(items) ? items.filter(Boolean) : [];
       if (!values.length) {
           return '<li class="suggestion-item"><span class="suggestion-item-content">暂无风险点</span></li>';
       }
       return values.map(item => `
           <li class="suggestion-item">
               <span class="suggestion-item-content">
                   <strong>${escapeHTML(item.risk || '风险点')}</strong>
                   ${item.basis ? `<br><span class="analysis-subtitle">依据</span> ${renderMarkdownInline(item.basis)}` : ''}
                   ${item.impact ? `<br><span class="analysis-subtitle">影响</span> ${renderMarkdownInline(item.impact)}` : ''}
               </span>
           </li>
       `).join('');
   }

   function renderFullComprehensiveAnalysisCard(card, data) {
       queueMicrotask(() => window.AnalyticsP1?.observeResult(card, data._analytics_task_id || '', currentAnalysisId));
       const analysisContent = card.querySelector('.analysis-content');
       card.querySelector('.analysis-loading').style.display = 'none';
       analysisContent.style.display = 'block';
       const analysis = normalizeFullComprehensiveAnalysis(data.analysis || {});
       currentFullComprehensiveAnalysis = analysis;

       analysisContent.innerHTML = `
           <div class="result-section">
               <div class="result-section-title">全量概览</div>
               <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.full_overview)}</div>
           </div>
           <div class="result-section">
               <div class="result-section-title">内容展开</div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">表达主线</div>
                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.content_expansion.mainline)}</div>
               </div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">节奏转折</div>
                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.content_expansion.rhythm)}</div>
               </div>
           </div>
           <div class="result-section">
               <div class="result-section-title">关键时刻</div>
               <ul class="suggestions-list">${renderFullMomentItems(analysis.key_moments)}</ul>
           </div>
           <div class="result-section">
               <div class="result-section-title">用户反馈</div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">共同关注</div>
                   <div class="hot-topics-list">${renderTopicTags(analysis.user_feedback.shared_topics)}</div>
               </div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">差异信号</div>
                   <ul class="suggestions-list">${renderFullDifferenceItems(analysis.user_feedback.difference_signals)}</ul>
               </div>
           </div>
           <div class="result-section">
               <div class="result-section-title">分歧与风险</div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">反馈差异</div>
                   <div class="result-section-body markdown-content">${renderMarkdownBlock(analysis.differences_and_risks.feedback_difference)}</div>
               </div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">风险点</div>
                   <ul class="suggestions-list">${renderFullRiskItems(analysis.differences_and_risks.risk_points)}</ul>
               </div>
           </div>
           <div class="result-section">
               <div class="result-section-title">优化方向</div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">内容复盘</div>
                   <ul class="suggestions-list">${renderSuggestionItems(analysis.optimization_directions.review)}</ul>
               </div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">后续选题</div>
                   <ul class="suggestions-list">${renderSuggestionItems(analysis.optimization_directions.topics)}</ul>
               </div>
               <div class="analysis-subsection">
                   <div class="analysis-subsection-title">剪辑互动</div>
                   <ul class="suggestions-list">${renderSuggestionItems(analysis.optimization_directions.editing)}</ul>
               </div>
           </div>
           ${shareReportPanelMarkup('full')}
       `;
       ensureShareReportPanel(analysisContent, 'full');
       refreshSharePanels();
   }

   async function fetchCustomAnalysisPrompt(kind) {
       const endpoint = kind === 'full'
           ? '/api/v2/custom-analysis/full'
           : kind === 'comment'
               ? '/api/v2/custom-analysis/comment'
               : kind === 'deep'
                   ? '/api/v2/custom-analysis/deep'
                   : '/api/v2/custom-analysis/content';
       const response = await fetch(endpoint, {
           method: 'POST',
           headers: {
               ...authHeaders({
                   'Content-Type': 'application/json'
               })
           },
           body: JSON.stringify({
               bvid: currentBvid,
               [ANALYSIS_ID_FIELD]: currentAnalysisId,
               ...buildAnalysisRequestOptions()
           })
       });
       const payload = await readJsonResponse(response, '分析材料准备失败，请稍后再试');
       if (!payload.success || !payload.data?.prompt) {
           throw new Error(payload.message || payload.error?.message || '分析材料准备失败');
       }
       return payload.data;
   }

   async function runCustomContentAnalysis(card) {
       const customConfig = getSavedVerifiedCustomModelConfig();
       if (!customConfig) {
           throw new Error('自定义接口未配置或未通过连通测试');
       }
       addLog('当前正在使用自主配置大模型 API', 'api');
       addLog('正在整理弹幕样本...');
       const bundle = await fetchCustomAnalysisPrompt('content');
       addLog(
           bundle.sample_mode === 'full'
               ? `采样模式：全量采样，已准备 ${bundle.sample_count} 条弹幕`
               : `采样模式：均衡采样，已准备 ${bundle.sample_count} 条样本`
       );
       addLog('正在调用自定义文本分析服务...', 'api');
       const ticker = startProgressTicker('自定义文本分析仍在执行');
       try {
           const analysis = await callCustomApi(customConfig, bundle.prompt);
           addLog('自定义接口已返回结果，正在整理弹幕分析报告...', 'api');
           renderContentAnalysisCard(card, { analysis });
           addLog('弹幕分析报告已生成', 'success');
       } catch (error) {
           addLog('自定义接口调用失败，请检查模型配置或服务状态', 'error');
           throw error;
       } finally {
           stopProgressTicker(ticker);
       }
   }

   async function runCustomDeepAnalysis(card) {
       const customConfig = getSavedVerifiedCustomModelConfig();
       if (!customConfig) {
           throw new Error('自定义接口未配置或未通过连通测试');
       }
       addLog('当前正在使用自主配置大模型 API', 'api');
       addLog('正在整理字幕与弹幕样本...');
       const bundle = await fetchCustomAnalysisPrompt('deep');
       addLog(
           bundle.sample_mode === 'full'
               ? `采样模式：全量采样，已准备 ${bundle.sample_count} 条弹幕`
               : `采样模式：均衡采样，已准备 ${bundle.sample_count} 条样本`
       );
       addLog('正在调用自定义文本分析服务...', 'api');
       const ticker = startProgressTicker('自定义文本分析仍在执行');
       try {
           const analysis = await callCustomApi(customConfig, bundle.prompt);
           addLog('自定义接口已返回结果，正在整理深度分析报告...', 'api');
           renderDeepAnalysisCard(card, { analysis });
           addLog('深度分析报告已生成', 'success');
       } catch (error) {
           addLog('自定义接口调用失败，请检查模型配置或服务状态', 'error');
           throw error;
       } finally {
           stopProgressTicker(ticker);
       }
   }

   async function runCustomCommentJointAnalysis(card) {
       const customConfig = getSavedVerifiedCustomModelConfig();
       if (!customConfig) {
           throw new Error('自定义接口未配置或未通过连通测试');
       }
       addLog('当前正在使用自主配置大模型 API', 'api');
       addLog('正在整理弹幕与评论数据...');
       const bundle = await fetchCustomAnalysisPrompt('comment');
       addLog(
           bundle.sample_mode === 'full'
               ? `采样模式：全量采样，已准备 ${bundle.sample_count} 条弹幕`
               : `采样模式：均衡采样，已准备 ${bundle.sample_count} 条样本`
       );
       addLog('正在调用自定义文本分析服务...', 'api');
       const ticker = startProgressTicker('自定义文本分析仍在执行');
       try {
           const analysis = await callCustomApi(customConfig, bundle.prompt);
           addLog('自定义接口已返回结果，正在整理评论联合分析报告...', 'api');
           renderCommentJointAnalysisCard(card, { analysis });
           addLog('评论联合分析报告已生成', 'success');
       } catch (error) {
           addLog('自定义接口调用失败，请检查模型配置或服务状态', 'error');
           throw error;
       } finally {
           stopProgressTicker(ticker);
       }
   }

   async function runCustomFullComprehensiveAnalysis(card) {
       const customConfig = getSavedVerifiedCustomModelConfig();
       if (!customConfig) {
           throw new Error('自定义接口未配置或未通过连通测试');
       }
       addLog('当前正在使用自主配置大模型 API', 'api');
       addLog('正在整理字幕、弹幕与评论数据...');
       const bundle = await fetchCustomAnalysisPrompt('full');
       addLog(
           bundle.sample_mode === 'full'
               ? `采样模式：全量采样，已准备 ${bundle.sample_count} 条弹幕`
               : `采样模式：均衡采样，已准备 ${bundle.sample_count} 条样本`
       );
       addLog('正在调用自定义文本分析服务...', 'api');
       const ticker = startProgressTicker('自定义文本分析仍在执行');
       try {
           const analysis = await callCustomApi(customConfig, bundle.prompt);
           addLog('自定义接口已返回结果，正在整理全量综合分析报告...', 'api');
           renderFullComprehensiveAnalysisCard(card, { analysis });
           addLog('全量综合分析报告已生成', 'success');
       } catch (error) {
           addLog('自定义接口调用失败，请检查模型配置或服务状态', 'error');
           throw error;
       } finally {
           stopProgressTicker(ticker);
       }
   }

   async function analyzeContent() {
       if (!currentBvid) {
           alert('请先分析弹幕');
           return;
       }
       if (!ensureAnalysisMaterialsReady()) {
           return;
       }

	       setActiveAnalysisTab('content');

	       closeLogStream();

	       document.getElementById('logContainer').innerHTML = '';
	       document.getElementById('analysisResults').innerHTML = '';
       currentContentAnalysis = null;

	       const button = document.getElementById('contentAnalysisBtn');
       const resultsContainer = document.getElementById('analysisResults');
       
       button.disabled = true;
       const card = createAnalysisResultCard('正在分析中...');
       
       resultsContainer.insertBefore(card, resultsContainer.firstChild);
       
       try {
           const customConfig = getSavedVerifiedCustomModelConfig();
           trackOpsEvent(customConfig ? 'custom_content_analysis_click' : 'builtin_content_analysis_click');
           if (customConfig) {
               await runCustomContentAnalysis(card);
           } else {
               window.AnalyticsP1?.newAttempt();
               const response = await fetch('/analyze_content', {
                   method: 'POST',
	                   headers: {
	                       ...authHeaders({
	                           'Content-Type': 'application/json'
	                       })
	                   },
	                   body: JSON.stringify({
	                       bvid: currentBvid,
			                   [ANALYSIS_ID_FIELD]: currentAnalysisId
	                   })
               });
               
	               const data = await readJsonResponse(response, '内容分析请求失败，请稍后重试');
               
	               if (data.success && data.job_id) {
	                   openLogStream(data.job_id);
	                   const result = await waitForJob(data.job_id);
                       addLog('文本分析服务已返回结果，正在整理弹幕分析报告...', 'api');
	                   renderContentAnalysisCard(card, result);
                       addLog('弹幕分析报告已生成', 'success');
	               } else {
	                   throw new Error(data.message || '分析失败');
	               }
           }
	       } catch (error) {
               currentContentAnalysis = null;
	           card.innerHTML = `
	               <div class="error">
	                   内容分析失败：${escapeHTML(error.message)}${trackShownError('error_analysis_shown', error.message) || ''}
	               </div>
	           `;
       } finally {
           button.disabled = false;
	           closeLogStream();
	       }
	   }

   const subtitleFileInput = document.getElementById('subtitleFile');
   if (subtitleFileInput) {
       subtitleFileInput.addEventListener('change', function(e) {
           const file = e.target.files[0];
           if (!file) return;
           trackOpsEvent('subtitle_file_selected');
           
           if (!currentBvid || !ensureAnalysisMaterialsReady()) {
               return;
           }

           setActiveAnalysisTab('deep');
           
           const statusSpan = document.getElementById('uploadStatus');
           const deepAnalysisBtn = document.getElementById('deepAnalysisBtn');
           
           const formData = new FormData();
	           formData.append('subtitle', file);
	           formData.append('bvid', currentBvid);
	           if (currentAnalysisId) {
			           formData.append(ANALYSIS_ID_FIELD, currentAnalysisId);
	           }
           
           statusSpan.textContent = '正在上传...';
           deepAnalysisBtn.disabled = true;
           
	           fetch('/upload_subtitle', {
	               method: 'POST',
	               headers: authHeaders(),
	               body: formData
	           })
	           .then(response => readJsonResponse(response, '字幕上传失败，请稍后重试'))
           .then(data => {
               if (data.success) {
                   if (data.analysis_id) {
                       currentAnalysisId = data.analysis_id;
                   }
                   statusSpan.textContent = '上传成功';
                   statusSpan.style.color = '#67c23a';
                   deepAnalysisBtn.disabled = false;
                   currentFullSubtitleReady = true;
                   updateFullUploadStatus();
               } else {
                   throw new Error(data.message);
               }
           })
           .catch(error => {
               statusSpan.textContent = '上传失败：' + error.message;
               statusSpan.style.color = '#f56c6c';
               trackShownError('error_upload_shown', error.message);
               deepAnalysisBtn.disabled = true;
               currentFullSubtitleReady = false;
               updateFullUploadStatus();
           });
       });
   }

   const commentJsonFileInput = document.getElementById('commentJsonFile');
   if (commentJsonFileInput) {
       commentJsonFileInput.addEventListener('change', async function(e) {
           const file = e.target.files[0];
           if (!file) {
               return;
           }
           trackOpsEvent('comment_file_selected');
           setActiveAnalysisTab('comment');
           document.getElementById('commentAnalysisResults').innerHTML = '';
           currentCommentJointAnalysis = null;
           setCommentUploadStatus(null);

           if (!currentBvid || !ensureAnalysisMaterialsReady()) {
               e.target.value = '';
               return;
           }

           const formData = new FormData();
           formData.append('comments', file);
           formData.append('bvid', currentBvid);
           if (currentAnalysisId) {
               formData.append(ANALYSIS_ID_FIELD, currentAnalysisId);
           }

           try {
               const response = await fetch('/upload_comments', {
                   method: 'POST',
                   headers: authHeaders(),
                   body: formData
               });
               const data = await readJsonResponse(response, '评论上传失败，请稍后重试');
               if (!data.success) {
                   throw new Error(data.message || '评论上传失败');
               }
               if (data.analysis_id) {
                   currentAnalysisId = data.analysis_id;
               }
               setCommentUploadStatus(data.summary || { bvid: currentBvid });
               currentFullCommentReady = true;
               updateFullUploadStatus();
               addLog('评论 JSON 已载入，可开始评论联合分析。', 'success');
           } catch (error) {
               currentCommentUploadReady = false;
               setCommentUploadStatus(null);
               currentFullCommentReady = false;
               updateFullUploadStatus();
               setInlineUploadStatus('commentUploadStatus', `上传失败：${error.message || '格式错误'}`, 'error');
               trackShownError('error_upload_shown', error.message || 'JSON');
               alert(error.message || '评论 JSON 解析失败');
               addLog(`评论 JSON 载入失败：${error.message || '格式错误'}`, 'error');
           } finally {
               e.target.value = '';
           }
       });
   }

   const fullSubtitleFileInput = document.getElementById('fullSubtitleFile');
   if (fullSubtitleFileInput) {
       fullSubtitleFileInput.addEventListener('change', async function(e) {
           const file = e.target.files[0];
           if (!file) {
               return;
           }
           trackOpsEvent('subtitle_file_selected');
           setActiveAnalysisTab('full');
           currentFullComprehensiveAnalysis = null;
           document.getElementById('fullAnalysisResults').innerHTML = '';

           if (!currentBvid || !ensureAnalysisMaterialsReady()) {
               e.target.value = '';
               return;
           }

           const formData = new FormData();
           formData.append('subtitle', file);
           formData.append('bvid', currentBvid);
           if (currentAnalysisId) {
               formData.append(ANALYSIS_ID_FIELD, currentAnalysisId);
           }

           setInlineUploadStatus('fullUploadStatus', '字幕正在上传...', 'pending');
           document.getElementById('fullAnalysisBtn').disabled = true;

           try {
               const response = await fetch('/upload_subtitle', {
                   method: 'POST',
                   headers: authHeaders(),
                   body: formData
               });
               const data = await readJsonResponse(response, '字幕上传失败，请稍后重试');
               if (!data.success) {
                   throw new Error(data.message || '字幕上传失败');
               }
               if (data.analysis_id) {
                   currentAnalysisId = data.analysis_id;
               }
               currentFullSubtitleReady = true;
               const deepStatus = document.getElementById('uploadStatus');
               if (deepStatus) {
                   deepStatus.textContent = '上传成功';
                   deepStatus.style.color = '#67c23a';
               }
               const deepButton = document.getElementById('deepAnalysisBtn');
               if (deepButton) {
                   deepButton.disabled = false;
               }
               updateFullUploadStatus();
               addLog(`字幕文件已载入：${file.name}`, 'success');
           } catch (error) {
               currentFullSubtitleReady = false;
               updateFullUploadStatus();
               setInlineUploadStatus('fullUploadStatus', `字幕上传失败：${error.message}`, 'error');
               trackShownError('error_upload_shown', error.message);
               addLog(`字幕文件载入失败：${error.message || '格式错误'}`, 'error');
           } finally {
               e.target.value = '';
           }
       });
   }

   const fullCommentJsonFileInput = document.getElementById('fullCommentJsonFile');
   if (fullCommentJsonFileInput) {
       fullCommentJsonFileInput.addEventListener('change', async function(e) {
           const file = e.target.files[0];
           if (!file) {
               return;
           }
           trackOpsEvent('comment_file_selected');
           setActiveAnalysisTab('full');
           currentFullComprehensiveAnalysis = null;
           document.getElementById('fullAnalysisResults').innerHTML = '';

           if (!currentBvid || !ensureAnalysisMaterialsReady()) {
               e.target.value = '';
               return;
           }

           const formData = new FormData();
           formData.append('comments', file);
           formData.append('bvid', currentBvid);
           if (currentAnalysisId) {
               formData.append(ANALYSIS_ID_FIELD, currentAnalysisId);
           }

           setInlineUploadStatus('fullUploadStatus', '评论 JSON 正在上传...', 'pending');
           document.getElementById('fullAnalysisBtn').disabled = true;

           try {
               const response = await fetch('/upload_comments', {
                   method: 'POST',
                   headers: authHeaders(),
                   body: formData
               });
               const data = await readJsonResponse(response, '评论上传失败，请稍后重试');
               if (!data.success) {
                   throw new Error(data.message || '评论上传失败');
               }
               if (data.analysis_id) {
                   currentAnalysisId = data.analysis_id;
               }
               currentFullCommentReady = true;
               setCommentUploadStatus(data.summary || { bvid: currentBvid });
               updateFullUploadStatus();
               addLog(`评论 JSON 已载入：${file.name}`, 'success');
           } catch (error) {
               currentFullCommentReady = false;
               updateFullUploadStatus();
               setInlineUploadStatus('fullUploadStatus', `评论上传失败：${error.message}`, 'error');
               trackShownError('error_upload_shown', error.message);
               addLog(`评论 JSON 载入失败：${error.message || '格式错误'}`, 'error');
           } finally {
               e.target.value = '';
           }
       });
   }

   async function startDeepAnalysis() {
       if (!currentBvid) {
           alert('请先分析弹幕');
           return;
       }
       if (!ensureAnalysisMaterialsReady()) {
           return;
       }

	       setActiveAnalysisTab('deep');

	       closeLogStream();

	       document.getElementById('logContainer').innerHTML = '';
	       document.getElementById('deepAnalysisResults').innerHTML = '';
       currentDeepAnalysis = null;

       const button = document.getElementById('deepAnalysisBtn');
       const resultsContainer = document.getElementById('deepAnalysisResults');
       
       button.disabled = true;
       const card = createAnalysisResultCard('正在进行深度分析...');
       
       resultsContainer.insertBefore(card, resultsContainer.firstChild);
       
       try {
           const customConfig = getSavedVerifiedCustomModelConfig();
           trackOpsEvent(customConfig ? 'custom_deep_analysis_click' : 'builtin_deep_analysis_click');
           if (customConfig) {
               await runCustomDeepAnalysis(card);
           } else {
               window.AnalyticsP1?.newAttempt();
               const response = await fetch('/deep_analysis', {
                   method: 'POST',
	                   headers: {
	                       ...authHeaders({
	                           'Content-Type': 'application/json'
	                       })
	                   },
	                   body: JSON.stringify({
	                       bvid: currentBvid,
			                   [ANALYSIS_ID_FIELD]: currentAnalysisId
	                   })
               });
               
	               const data = await readJsonResponse(response, '深度分析请求失败，请稍后重试');
               
	               if (data.success && data.job_id) {
	                   openLogStream(data.job_id);
	                   const result = await waitForJob(data.job_id);
                       addLog('文本分析服务已返回结果，正在整理深度分析报告...', 'api');
	                   renderDeepAnalysisCard(card, result);
                       addLog('深度分析报告已生成', 'success');
	               } else {
	                   throw new Error(data.message || '分析失败');
	               }
           }
	       } catch (error) {
               currentDeepAnalysis = null;
	           card.innerHTML = `
	               <div class="error">
	                   深度分析失败：${escapeHTML(error.message)}${trackShownError('error_analysis_shown', error.message) || ''}
	               </div>
	           `;
       } finally {
           button.disabled = false;
	           closeLogStream();
	       }
	   }

   async function startCommentJointAnalysis() {
       if (!currentBvid) {
           alert('请先分析弹幕');
           return;
       }
       if (!ensureAnalysisMaterialsReady()) {
           return;
       }
       if (!currentCommentUploadReady) {
           alert('请先上传评论 JSON');
           return;
       }

       setActiveAnalysisTab('comment');
       closeLogStream();

       document.getElementById('logContainer').innerHTML = '';
       document.getElementById('commentAnalysisResults').innerHTML = '';
       currentCommentJointAnalysis = null;

       const button = document.getElementById('commentAnalysisBtn');
       const resultsContainer = document.getElementById('commentAnalysisResults');

       button.disabled = true;
       const card = createAnalysisResultCard('正在进行评论联合分析...');

       resultsContainer.insertBefore(card, resultsContainer.firstChild);

       try {
           const customConfig = getSavedVerifiedCustomModelConfig();
           trackOpsEvent(customConfig ? 'custom_comment_analysis_click' : 'builtin_comment_analysis_click');
           if (customConfig) {
               await runCustomCommentJointAnalysis(card);
           } else {
               window.AnalyticsP1?.newAttempt();
               const response = await fetch('/comment_analysis', {
                   method: 'POST',
                   headers: {
                       ...authHeaders({
                           'Content-Type': 'application/json'
                       })
                   },
                   body: JSON.stringify({
                       bvid: currentBvid,
                       [ANALYSIS_ID_FIELD]: currentAnalysisId
                   })
               });

               const data = await readJsonResponse(response, '评论联合分析请求失败，请稍后重试');

               if (data.success && data.job_id) {
                   openLogStream(data.job_id);
                   const result = await waitForJob(data.job_id);
                   addLog('文本分析服务已返回结果，正在整理评论联合分析报告...', 'api');
                   renderCommentJointAnalysisCard(card, result);
                   addLog('评论联合分析报告已生成', 'success');
               } else {
                   throw new Error(data.message || '分析失败');
               }
           }
       } catch (error) {
           currentCommentJointAnalysis = null;
           card.innerHTML = `
               <div class="error">
                   评论联合分析失败：${escapeHTML(error.message)}${trackShownError('error_analysis_shown', error.message) || ''}
               </div>
           `;
       } finally {
           button.disabled = !currentCommentUploadReady;
           closeLogStream();
       }
   }

   async function startFullComprehensiveAnalysis() {
       if (!currentBvid) {
           alert('请先分析弹幕');
           return;
       }
       if (!ensureAnalysisMaterialsReady()) {
           return;
       }
       if (!currentFullSubtitleReady || !currentFullCommentReady) {
           alert('请先上传字幕文件和评论 JSON');
           updateFullUploadStatus();
           return;
       }

       setActiveAnalysisTab('full');
       closeLogStream();

       document.getElementById('logContainer').innerHTML = '';
       document.getElementById('fullAnalysisResults').innerHTML = '';
       currentFullComprehensiveAnalysis = null;

       const button = document.getElementById('fullAnalysisBtn');
       const resultsContainer = document.getElementById('fullAnalysisResults');

       button.disabled = true;
       const card = createAnalysisResultCard('正在进行全量综合分析...');

       resultsContainer.insertBefore(card, resultsContainer.firstChild);

       try {
           const customConfig = getSavedVerifiedCustomModelConfig();
           trackOpsEvent(customConfig ? 'custom_full_analysis_click' : 'builtin_full_analysis_click');
           if (customConfig) {
               await runCustomFullComprehensiveAnalysis(card);
           } else {
               window.AnalyticsP1?.newAttempt();
               const response = await fetch('/full_analysis', {
                   method: 'POST',
                   headers: {
                       ...authHeaders({
                           'Content-Type': 'application/json'
                       })
                   },
                   body: JSON.stringify({
                       bvid: currentBvid,
                       [ANALYSIS_ID_FIELD]: currentAnalysisId
                   })
               });

               const data = await readJsonResponse(response, '全量综合分析请求失败，请稍后重试');

               if (data.success && data.job_id) {
                   openLogStream(data.job_id);
                   const result = await waitForJob(data.job_id);
                   addLog('文本分析服务已返回结果，正在整理全量综合分析报告...', 'api');
                   renderFullComprehensiveAnalysisCard(card, result);
                   addLog('全量综合分析报告已生成', 'success');
               } else {
                   throw new Error(data.message || '分析失败');
               }
           }
       } catch (error) {
           currentFullComprehensiveAnalysis = null;
           card.innerHTML = `
               <div class="error">
                   全量综合分析失败：${escapeHTML(error.message)}${trackShownError('error_analysis_shown', error.message) || ''}
               </div>
           `;
       } finally {
           button.disabled = !(currentFullSubtitleReady && currentFullCommentReady);
           closeLogStream();
       }
   }
