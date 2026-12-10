(function () {
    'use strict';

    var SESSION_SEEN_PREFIX = 'studyhub_push_seen_';
    var LAST_PRINCIPAL_KEY = 'studyhub_push_last_principal';

    function csrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.content) return meta.content;
        var input = document.querySelector('input[name="csrf_token"]');
        return input ? input.value : '';
    }

    function readJsonAttr(el, name) {
        if (!el || !el.dataset || !el.dataset[name]) return null;
        return el.dataset[name];
    }

    function urlBase64ToUint8Array(base64String) {
        var normalized = String(base64String || '').trim();
        var padding = '='.repeat((4 - (normalized.length % 4)) % 4);
        var base64 = (normalized + padding).replace(/-/g, '+').replace(/_/g, '/');
        var rawData = window.atob(base64);
        var outputArray = new Uint8Array(rawData.length);
        for (var i = 0; i < rawData.length; i += 1) {
            outputArray[i] = rawData.charCodeAt(i);
        }
        return outputArray;
    }

    // Minimal pure-JS SHA-256 fallback for environments without crypto.subtle.
    function sha256Fallback(ascii) {
        function rightRotate(value, amount) {
            return (value >>> amount) | (value << (32 - amount));
        }
        var maxWord = Math.pow(2, 32);
        var result = '';
        var words = [];
        var asciiBitLength = ascii.length * 8;
        var hash = [];
        var k = [];
        var primeCounter = 0;
        var isComposite = {};
        for (var candidate = 2; primeCounter < 64; candidate += 1) {
            if (!isComposite[candidate]) {
                for (var i = 0; i < 313; i += candidate) {
                    isComposite[i] = candidate;
                }
                hash[primeCounter] = (Math.pow(candidate, 0.5) * maxWord) | 0;
                k[primeCounter] = (Math.pow(candidate, 1 / 3) * maxWord) | 0;
                primeCounter += 1;
            }
        }
        ascii += '\x80';
        while ((ascii.length % 64) - 56) ascii += '\x00';
        for (var j = 0; j < ascii.length; j += 1) {
            var c = ascii.charCodeAt(j);
            words[j >> 2] |= c << (((3 - j) % 4) * 8);
        }
        words[words.length] = (asciiBitLength / maxWord) | 0;
        words[words.length] = asciiBitLength;

        for (var idx = 0; idx < words.length;) {
            var w = words.slice(idx, (idx += 16));
            var oldHash = hash.slice(0);
            for (var r = 0; r < 64; r += 1) {
                var w15 = w[r - 15];
                var w2 = w[r - 2];
                var a = hash[0];
                var e = hash[4];
                var temp1 =
                    hash[7] +
                    (rightRotate(e, 6) ^ rightRotate(e, 11) ^ rightRotate(e, 25)) +
                    ((e & hash[5]) ^ (~e & hash[6])) +
                    k[r] +
                    (w[r] = r < 16 ? w[r] : (
                        w[r - 16] +
                        (rightRotate(w15, 7) ^ rightRotate(w15, 18) ^ (w15 >>> 3)) +
                        w[r - 7] +
                        (rightRotate(w2, 17) ^ rightRotate(w2, 19) ^ (w2 >>> 10))
                    ) | 0);
                var temp2 =
                    (rightRotate(a, 2) ^ rightRotate(a, 13) ^ rightRotate(a, 22)) +
                    ((a & hash[1]) ^ (a & hash[2]) ^ (hash[1] & hash[2]));
                hash = [(temp1 + temp2) | 0].concat(hash);
                hash[4] = (hash[4] + temp1) | 0;
                hash.pop();
            }
            for (var h = 0; h < 8; h += 1) {
                hash[h] = (hash[h] + oldHash[h]) | 0;
            }
        }
        for (var m = 0; m < 8; m += 1) {
            for (var b = 3; b >= 0; b -= 1) {
                var val = (hash[m] >> (b * 8)) & 255;
                result += (val < 16 ? '0' : '') + val.toString(16);
            }
        }
        return result;
    }

    function sha256Hex(text) {
        var str = String(text || '');
        if (window.crypto && window.crypto.subtle && typeof TextEncoder === 'function') {
            var encoded = new TextEncoder().encode(str);
            return window.crypto.subtle.digest('SHA-256', encoded).then(function (buf) {
                var bytes = new Uint8Array(buf);
                var hex = '';
                for (var i = 0; i < bytes.length; i += 1) {
                    hex += bytes[i].toString(16).padStart(2, '0');
                }
                return hex;
            }).catch(function () {
                return sha256Fallback(str);
            });
        }
        return Promise.resolve(sha256Fallback(str));
    }

    function collectDeviceHints() {
        if (!navigator.userAgentData || typeof navigator.userAgentData.getHighEntropyValues !== 'function') {
            return Promise.resolve(null);
        }
        return navigator.userAgentData.getHighEntropyValues([
            'model', 'platform', 'platformVersion', 'mobile', 'fullVersionList'
        ]).then(function (hints) {
            return {
                model: hints.model || '',
                platform: hints.platform || '',
                platformVersion: hints.platformVersion || '',
                mobile: Boolean(hints.mobile),
                fullVersionList: Array.isArray(hints.fullVersionList) ? hints.fullVersionList.slice(0, 6) : []
            };
        }).catch(function () {
            return null;
        });
    }

    function detectPushSupport() {
        var hasNotification = typeof window.Notification !== 'undefined' && typeof window.Notification.requestPermission === 'function';
        var hasServiceWorker = Boolean(navigator.serviceWorker && typeof navigator.serviceWorker.register === 'function');
        var hasPushManager = 'PushManager' in window;
        return {
            supported: hasNotification && hasServiceWorker && hasPushManager,
            hasNotification: hasNotification,
            hasServiceWorker: hasServiceWorker,
            hasPushManager: hasPushManager
        };
    }

    function permissionDeniedGuide() {
        return 'Notifications are blocked in your browser. To enable them, click the lock/site-settings icon beside the address bar, set Notifications to "Allow", then click Enable Notifications again.';
    }

    function unsupportedBrowserGuide() {
        var ua = (navigator.userAgent || '').toLowerCase();
        var isIOS = /iphone|ipad|ipod/.test(ua);
        if (isIOS) {
            return 'To enable OS notifications on iPhone/iPad, tap Share -> "Add to Home Screen", then open StudyHub from your Home Screen app.';
        }
        return 'Your current browser does not support Web Push notifications. Try Chrome, Edge, Firefox, or Safari (installed web app).';
    }

    function buildAdminNotificationItem(item) {
        var wrapper = document.createElement('article');
        wrapper.className = 'list-group-item notification-entry p-3' + (item.is_read ? '' : ' unread bg-primary bg-opacity-10');
        wrapper.dataset.adminNotificationId = String(item.id);

        var row = document.createElement('div');
        row.className = 'd-flex justify-content-between align-items-start gap-3';

        var left = document.createElement('div');
        var title = document.createElement('h2');
        title.className = 'h6 fw-semibold mb-1';
        title.textContent = item.title || 'Admin Notification';
        var msg = document.createElement('p');
        msg.className = 'text-secondary small mb-2';
        msg.textContent = item.message || '';
        left.appendChild(title);
        left.appendChild(msg);

        if (item.link) {
            var link = document.createElement('a');
            link.href = item.link;
            link.className = 'small font-mono text-decoration-none fw-semibold';
            link.textContent = 'Open ->';
            left.appendChild(link);
        }

        var right = document.createElement('div');
        right.className = 'text-end flex-shrink-0';
        var badge = document.createElement('span');
        badge.className = 'badge font-mono ' + (item.is_read ? 'bg-secondary bg-opacity-10 text-secondary' : 'bg-primary bg-opacity-10 text-primary');
        badge.textContent = item.is_read ? 'Read' : 'Unread';
        right.appendChild(badge);

        if (!item.is_read) {
            var markBtn = document.createElement('button');
            markBtn.type = 'button';
            markBtn.className = 'btn btn-sm btn-link text-secondary text-decoration-none d-block mt-1 p-0 font-mono';
            markBtn.dataset.adminMarkRead = String(item.id);
            markBtn.textContent = 'Mark read';
            right.appendChild(markBtn);
        }

        row.appendChild(left);
        row.appendChild(right);
        wrapper.appendChild(row);
        return wrapper;
    }

    document.addEventListener('DOMContentLoaded', function () {
        var ctxEl = document.body;
        var mode = readJsonAttr(ctxEl, 'pushMode') || 'user';
        var isAdmin = mode === 'admin';
        var configUrl = readJsonAttr(ctxEl, 'pushConfigUrl');
        var subscribeUrl = readJsonAttr(ctxEl, 'pushSubscribeUrl');
        var unsubscribeUrl = readJsonAttr(ctxEl, 'pushUnsubscribeUrl');
        var dismissUrl = readJsonAttr(ctxEl, 'pushDismissUrl');
        var removeDeviceUrlTpl = readJsonAttr(ctxEl, 'pushRemoveDeviceUrl');
        var preferencesUrl = readJsonAttr(ctxEl, 'pushPreferencesUrl');
        var pushEligible = readJsonAttr(ctxEl, 'pushEligible') === 'true';

        if (!configUrl) return;

        var bannerEl = document.getElementById('pushOnboardingBanner');
        var enableBtn = document.getElementById('pushOnboardingEnableBtn');
        var laterBtn = document.getElementById('pushOnboardingLaterBtn');
        var closeBtn = document.getElementById('pushOnboardingCloseBtn');
        var bannerStatusEl = document.getElementById('pushOnboardingStatus');

        var settingsPanels = document.querySelectorAll('[data-push-settings-panel]');
        var cachedConfig = null;
        var currentEndpointHash = null;
        var currentBrowserSub = null;
        var busy = false;

        function requestHeaders(isBackground, includeJson) {
            var headers = { 'Accept': 'application/json' };
            if (includeJson) {
                headers['Content-Type'] = 'application/json';
                headers['X-CSRF-Token'] = csrfToken();
            }
            if (isAdmin && isBackground) {
                headers['X-Admin-Background'] = '1';
            }
            return headers;
        }

        function safeSessionGet(key) {
            try { return window.sessionStorage.getItem(key); } catch (_e) { return null; }
        }
        function safeSessionSet(key, val) {
            try { window.sessionStorage.setItem(key, val); } catch (_e) {}
        }
        function safeSessionRemove(key) {
            try { window.sessionStorage.removeItem(key); } catch (_e) {}
        }

        function getBrowserSubscription() {
            var support = detectPushSupport();
            if (!support.hasServiceWorker || !support.hasPushManager) {
                return Promise.resolve(null);
            }
            return navigator.serviceWorker.getRegistration('/').then(function (reg) {
                if (reg && reg.pushManager) {
                    return reg.pushManager.getSubscription();
                }
                return null;
            }).catch(function () {
                return null;
            });
        }

        function setBannerMessage(text, tone) {
            if (!bannerStatusEl) return;
            bannerStatusEl.textContent = text || '';
            bannerStatusEl.className = 'small mt-2 mb-0 ' + (
                tone === 'success' ? 'text-success' :
                tone === 'warning' ? 'text-warning' :
                tone === 'danger' ? 'text-danger' : 'text-secondary'
            );
        }

        function positionBannerSafely() {
            if (!bannerEl) return;
            var cookieBanner = document.getElementById('cookieConsentBanner');
            if (cookieBanner && cookieBanner.offsetParent !== null) {
                bannerEl.classList.add('push-above-cookie-banner');
            } else {
                bannerEl.classList.remove('push-above-cookie-banner');
            }
        }

        function showBanner(principalKey) {
            if (!bannerEl) return;
            positionBannerSafely();
            bannerEl.hidden = false;
            bannerEl.setAttribute('aria-hidden', 'false');
            safeSessionSet(SESSION_SEEN_PREFIX + principalKey, '1');
        }

        function hideBanner() {
            if (!bannerEl) return;
            bannerEl.hidden = true;
            bannerEl.setAttribute('aria-hidden', 'true');
        }

        function renderSettingsPanels(config, sub, endpointHash) {
            if (!settingsPanels.length) return;
            var support = detectPushSupport();
            var perm = support.hasNotification ? window.Notification.permission : 'unsupported';
            var ownHashes = (config && Array.isArray(config.own_endpoint_hashes)) ? config.own_endpoint_hashes : [];
            var isThisDeviceSubscribed = Boolean(sub && endpointHash && ownHashes.indexOf(endpointHash) !== -1);
            var devices = (config && Array.isArray(config.devices)) ? config.devices : [];

            settingsPanels.forEach(function (panel) {
                var statusBadge = panel.querySelector('[data-push-status-badge]');
                var statusText = panel.querySelector('[data-push-status-text]');
                var enableAction = panel.querySelector('[data-push-enable-btn]');
                var disableAction = panel.querySelector('[data-push-disable-btn]');
                var helpBox = panel.querySelector('[data-push-help-box]');
                var devicesList = panel.querySelector('[data-push-devices-list]');

                if (!config || !config.configured) {
                    if (statusBadge) {
                        statusBadge.className = 'badge bg-secondary bg-opacity-10 text-secondary border font-mono';
                        statusBadge.textContent = 'Unavailable';
                    }
                    if (statusText) statusText.textContent = 'Web Push VAPID keys are not configured on this server yet.';
                    if (enableAction) enableAction.disabled = true;
                    if (disableAction) disableAction.hidden = true;
                } else if (!support.supported) {
                    if (statusBadge) {
                        statusBadge.className = 'badge bg-warning bg-opacity-10 text-warning border font-mono';
                        statusBadge.textContent = 'Unsupported';
                    }
                    if (statusText) statusText.textContent = unsupportedBrowserGuide();
                    if (enableAction) enableAction.hidden = false;
                    if (disableAction) disableAction.hidden = true;
                } else if (perm === 'denied') {
                    if (statusBadge) {
                        statusBadge.className = 'badge bg-danger bg-opacity-10 text-danger border font-mono';
                        statusBadge.textContent = 'Blocked in Browser';
                    }
                    if (statusText) statusText.textContent = permissionDeniedGuide();
                    if (helpBox) helpBox.hidden = false;
                    if (enableAction) enableAction.hidden = false;
                    if (disableAction) disableAction.hidden = true;
                } else if (isThisDeviceSubscribed) {
                    if (statusBadge) {
                        statusBadge.className = 'badge bg-success bg-opacity-10 text-success border font-mono';
                        statusBadge.textContent = 'Enabled';
                    }
                    if (statusText) statusText.textContent = 'Real-time OS push notifications are active on this device.';
                    if (helpBox) helpBox.hidden = true;
                    if (enableAction) enableAction.hidden = true;
                    if (disableAction) disableAction.hidden = false;
                } else {
                    if (statusBadge) {
                        statusBadge.className = 'badge bg-primary bg-opacity-10 text-primary border font-mono';
                        statusBadge.textContent = 'Not Enabled';
                    }
                    if (statusText) statusText.textContent = 'Enable notifications to receive instant updates on this device.';
                    if (helpBox) helpBox.hidden = true;
                    if (enableAction) enableAction.hidden = false;
                    if (disableAction) disableAction.hidden = true;
                }

                if (devicesList) {
                    devicesList.replaceChildren();
                    if (!devices.length) {
                        var empty = document.createElement('p');
                        empty.className = 'text-muted small mb-0';
                        empty.textContent = 'No registered push devices for this account yet.';
                        devicesList.appendChild(empty);
                    } else {
                        devices.forEach(function (dev) {
                            var row = document.createElement('div');
                            row.className = 'd-flex flex-wrap justify-content-between align-items-center gap-2 py-2 border-bottom';

                            var meta = document.createElement('div');
                            meta.className = 'min-w-0';
                            var nameEl = document.createElement('div');
                            nameEl.className = 'small fw-semibold';
                            nameEl.textContent = dev.device_name || 'Unknown Device';
                            if (endpointHash && dev.endpoint_hash === endpointHash) {
                                var here = document.createElement('span');
                                here.className = 'badge bg-primary bg-opacity-10 text-primary ms-2 font-mono';
                                here.textContent = 'This Device';
                                nameEl.appendChild(here);
                            }
                            var stateEl = document.createElement('div');
                            stateEl.className = 'text-muted font-mono';
                            stateEl.style.fontSize = '0.74rem';
                            stateEl.textContent = (dev.is_active ? 'Active' : 'Disabled');
                            meta.appendChild(nameEl);
                            meta.appendChild(stateEl);

                            var removeBtn = document.createElement('button');
                            removeBtn.type = 'button';
                            removeBtn.className = 'btn btn-outline-danger btn-sm';
                            removeBtn.textContent = 'Remove';
                            removeBtn.addEventListener('click', function () {
                                removeRegisteredDevice(dev.id, dev.endpoint_hash === endpointHash);
                            });

                            row.appendChild(meta);
                            row.appendChild(removeBtn);
                            devicesList.appendChild(row);
                        });
                    }
                }

                if (config && config.preferences) {
                    panel.querySelectorAll('[data-push-pref]').forEach(function (checkbox) {
                        var field = checkbox.dataset.pushPref;
                        if (Object.prototype.hasOwnProperty.call(config.preferences, field)) {
                            checkbox.checked = Boolean(config.preferences[field]);
                        }
                    });
                }
            });
        }

        function refreshPushState() {
            return fetch(configUrl, {
                method: 'GET',
                credentials: 'same-origin',
                headers: requestHeaders(true, false)
            })
            .then(function (resp) {
                if (!resp.ok) return null;
                return resp.json();
            })
            .then(function (config) {
                if (!config || !config.success) return null;
                cachedConfig = config;

                var lastPrincipal = safeSessionGet(LAST_PRINCIPAL_KEY);
                if (lastPrincipal && lastPrincipal !== config.principal_key) {
                    safeSessionRemove(SESSION_SEEN_PREFIX + config.principal_key);
                }
                safeSessionSet(LAST_PRINCIPAL_KEY, config.principal_key || 'guest');

                return getBrowserSubscription().then(function (sub) {
                    currentBrowserSub = sub;
                    if (!sub || !sub.endpoint) {
                        currentEndpointHash = null;
                        return { config: config, sub: null, hash: null };
                    }
                    return sha256Hex(sub.endpoint).then(function (hash) {
                        currentEndpointHash = hash;
                        return { config: config, sub: sub, hash: hash };
                    });
                });
            })
            .then(function (state) {
                if (!state) return;
                renderSettingsPanels(state.config, state.sub, state.hash);

                if (!pushEligible || !bannerEl || !state.config.configured) return;

                var support = detectPushSupport();
                var perm = support.hasNotification ? window.Notification.permission : 'default';
                if (perm === 'denied') return;

                var ownHashes = Array.isArray(state.config.own_endpoint_hashes)
                    ? state.config.own_endpoint_hashes : [];
                var alreadySubscribed = Boolean(state.sub && state.hash && ownHashes.indexOf(state.hash) !== -1);
                var seenInSession = safeSessionGet(SESSION_SEEN_PREFIX + state.config.principal_key) === '1';

                if (!alreadySubscribed && !state.config.is_dismissed && !seenInSession) {
                    showBanner(state.config.principal_key);
                }
            })
            .catch(function () {});
        }

        function handleEnableClick(feedbackCb) {
            if (busy) return;
            var support = detectPushSupport();
            if (!support.supported) {
                feedbackCb(unsupportedBrowserGuide(), 'warning');
                return;
            }
            if (window.Notification.permission === 'denied') {
                feedbackCb(permissionDeniedGuide(), 'warning');
                refreshPushState();
                return;
            }
            if (!cachedConfig || !cachedConfig.configured || !cachedConfig.vapid_public_key) {
                feedbackCb('Notifications are not configured yet on this server.', 'warning');
                return;
            }

            busy = true;
            feedbackCb('Waiting for browser permission...', 'secondary');

            // Must call requestPermission directly inside user click handler.
            window.Notification.requestPermission()
                .then(function (permission) {
                    if (permission === 'denied') {
                        feedbackCb(permissionDeniedGuide(), 'warning');
                        throw new Error('permission_denied');
                    }
                    if (permission !== 'granted') {
                        feedbackCb('Notification permission was dismissed. You can enable it later anytime.', 'secondary');
                        throw new Error('permission_default');
                    }
                    return navigator.serviceWorker.register('/service-worker.js', { scope: '/' })
                        .then(function () { return navigator.serviceWorker.ready; });
                })
                .then(function (reg) {
                    return reg.pushManager.getSubscription().then(function (existing) {
                        if (existing) return existing;
                        return reg.pushManager.subscribe({
                            userVisibleOnly: true,
                            applicationServerKey: urlBase64ToUint8Array(cachedConfig.vapid_public_key)
                        });
                    });
                })
                .then(function (subscription) {
                    return collectDeviceHints().then(function (hints) {
                        return { subscription: subscription, hints: hints };
                    });
                })
                .then(function (bundle) {
                    var subJson = typeof bundle.subscription.toJSON === 'function'
                        ? bundle.subscription.toJSON()
                        : bundle.subscription;
                    return fetch(subscribeUrl, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: requestHeaders(false, true),
                        body: JSON.stringify({
                            subscription: subJson,
                            device_hints: bundle.hints
                        })
                    }).then(function (resp) {
                        return resp.json().then(function (data) {
                            if (!resp.ok || !data.success) {
                                throw new Error(data.message || 'Could not save subscription.');
                            }
                            return data;
                        });
                    });
                })
                .then(function (data) {
                    feedbackCb(data.message || 'Notifications enabled for this device!', 'success');
                    refreshPushState();
                    if (bannerEl && !bannerEl.hidden) {
                        window.setTimeout(hideBanner, 1600);
                    }
                })
                .catch(function (err) {
                    if (err && (err.message === 'permission_denied' || err.message === 'permission_default')) {
                        refreshPushState();
                        return;
                    }
                    feedbackCb((err && err.message) || 'Could not enable notifications. Please try again.', 'danger');
                })
                .finally(function () {
                    busy = false;
                });
        }

        function handleDisableClick(feedbackCb) {
            if (busy || !unsubscribeUrl) return;
            busy = true;
            var endpoint = currentBrowserSub ? currentBrowserSub.endpoint : null;
            var unsubPromise = currentBrowserSub && typeof currentBrowserSub.unsubscribe === 'function'
                ? currentBrowserSub.unsubscribe().catch(function () {})
                : Promise.resolve();

            unsubPromise.then(function () {
                return fetch(unsubscribeUrl, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: requestHeaders(false, true),
                    body: JSON.stringify({ endpoint: endpoint })
                });
            })
            .then(function (resp) { return resp.json(); })
            .then(function () {
                feedbackCb('Notifications disabled on this device.', 'secondary');
                refreshPushState();
            })
            .catch(function () {
                feedbackCb('Could not disable notifications right now.', 'danger');
            })
            .finally(function () {
                busy = false;
            });
        }

        function removeRegisteredDevice(subId, isCurrentDevice) {
            if (!removeDeviceUrlTpl) return;
            var targetUrl = removeDeviceUrlTpl.replace(/\/0\/remove$/, '/' + encodeURIComponent(String(subId)) + '/remove');
            var unsubPromise = (isCurrentDevice && currentBrowserSub && typeof currentBrowserSub.unsubscribe === 'function')
                ? currentBrowserSub.unsubscribe().catch(function () {})
                : Promise.resolve();

            unsubPromise.then(function () {
                return fetch(targetUrl, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: requestHeaders(false, true),
                    body: JSON.stringify({})
                });
            })
            .then(function () { refreshPushState(); })
            .catch(function () {});
        }

        function dismissOnboarding() {
            hideBanner();
            if (!dismissUrl) return;
            fetch(dismissUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: requestHeaders(false, true),
                body: JSON.stringify({})
            }).catch(function () {});
        }

        if (enableBtn) {
            enableBtn.addEventListener('click', function () {
                handleEnableClick(setBannerMessage);
            });
        }
        if (laterBtn) {
            laterBtn.addEventListener('click', dismissOnboarding);
        }
        if (closeBtn) {
            closeBtn.addEventListener('click', dismissOnboarding);
        }
        if (bannerEl) {
            bannerEl.addEventListener('keydown', function (ev) {
                if (ev.key === 'Escape') {
                    dismissOnboarding();
                }
            });
        }

        settingsPanels.forEach(function (panel) {
            var panelStatus = panel.querySelector('[data-push-panel-feedback]');
            var panelFeedback = function (msg, tone) {
                if (!panelStatus) return;
                panelStatus.textContent = msg || '';
                panelStatus.className = 'small mt-2 mb-0 ' + (
                    tone === 'success' ? 'text-success' :
                    tone === 'warning' ? 'text-warning' :
                    tone === 'danger' ? 'text-danger' : 'text-secondary'
                );
            };
            var enBtn = panel.querySelector('[data-push-enable-btn]');
            var disBtn = panel.querySelector('[data-push-disable-btn]');
            if (enBtn) {
                enBtn.addEventListener('click', function () {
                    handleEnableClick(panelFeedback);
                });
            }
            if (disBtn) {
                disBtn.addEventListener('click', function () {
                    handleDisableClick(panelFeedback);
                });
            }
            var savePrefsBtn = panel.querySelector('[data-push-save-prefs-btn]');
            var prefsStatus = panel.querySelector('[data-push-prefs-status]');
            if (savePrefsBtn && preferencesUrl) {
                savePrefsBtn.addEventListener('click', function () {
                    var prefsPayload = {};
                    panel.querySelectorAll('[data-push-pref]').forEach(function (checkbox) {
                        prefsPayload[checkbox.dataset.pushPref] = Boolean(checkbox.checked);
                    });
                    if (prefsStatus) {
                        prefsStatus.textContent = 'Saving...';
                        prefsStatus.className = 'small text-secondary';
                    }
                    fetch(preferencesUrl, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: requestHeaders(false, true),
                        body: JSON.stringify({ preferences: prefsPayload })
                    })
                    .then(function (resp) { return resp.json().then(function (d) { return { ok: resp.ok, data: d }; }); })
                    .then(function (res) {
                        if (!res.ok || !res.data.success) {
                            throw new Error((res.data && res.data.message) || 'Could not save preferences.');
                        }
                        if (prefsStatus) {
                            prefsStatus.textContent = res.data.message || 'Preferences saved.';
                            prefsStatus.className = 'small text-success';
                        }
                    })
                    .catch(function (err) {
                        if (prefsStatus) {
                            prefsStatus.textContent = (err && err.message) || 'Save failed.';
                            prefsStatus.className = 'small text-danger';
                        }
                    });
                });
            }
        });

        // Admin in-app notification controls
        if (isAdmin) {
            var adminNotifBadge = document.getElementById('adminNotificationBadge');
            var adminApiUrl = readJsonAttr(ctxEl, 'adminNotificationsUrl');
            var adminReadAllBtn = document.getElementById('adminMarkAllNotificationsRead');
            var adminListEl = document.getElementById('adminNotificationHistory');

            function refreshAdminNotifications() {
                if (!adminApiUrl) return;
                fetch(adminApiUrl, {
                    method: 'GET',
                    credentials: 'same-origin',
                    headers: requestHeaders(true, false)
                })
                .then(function (r) { return r.ok ? r.json() : null; })
                .then(function (data) {
                    if (!data || !data.success) return;
                    if (adminNotifBadge) {
                        var count = Number(data.unread_count || 0);
                        adminNotifBadge.textContent = count > 99 ? '99+' : String(count);
                        adminNotifBadge.hidden = count <= 0;
                    }
                    if (adminListEl && Array.isArray(data.notifications) && data.notifications.length) {
                        if (!adminListEl.dataset.initialServerRendered) {
                            adminListEl.replaceChildren();
                            data.notifications.forEach(function (item) {
                                adminListEl.appendChild(buildAdminNotificationItem(item));
                            });
                        }
                    }
                })
                .catch(function () {});
            }

            if (adminListEl) {
                adminListEl.addEventListener('click', function (ev) {
                    var btn = ev.target.closest('[data-admin-mark-read]');
                    if (!btn) return;
                    var id = btn.dataset.adminMarkRead;
                    var readTpl = readJsonAttr(adminListEl, 'markReadUrl');
                    if (!readTpl) return;
                    fetch(readTpl.replace(/0\/read$/, encodeURIComponent(id) + '/read'), {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: requestHeaders(false, true),
                        body: JSON.stringify({})
                    }).then(function (r) {
                        if (r.ok) window.location.reload();
                    }).catch(function () {});
                });
            }

            if (adminReadAllBtn) {
                adminReadAllBtn.addEventListener('click', function () {
                    var readAllUrl = adminReadAllBtn.dataset.readAllUrl;
                    if (!readAllUrl) return;
                    fetch(readAllUrl, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: requestHeaders(false, true),
                        body: JSON.stringify({})
                    }).then(function (r) {
                        if (r.ok) window.location.reload();
                    }).catch(function () {});
                });
            }

            refreshAdminNotifications();
        }

        refreshPushState();
    });
})();
