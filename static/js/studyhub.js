(function () {
    'use strict';

    function csrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.content) return meta.content;
        var input = document.querySelector('input[name="csrf_token"]');
        return input ? (input.value || '') : '';
    }

    function safeLink(value) {
        if (!value) return '';
        try {
            var url = new URL(value, window.location.origin);
            if (url.origin === window.location.origin && value.charAt(0) === '/') {
                return url.href;
            }
            return url.protocol === 'https:' ? url.href : '';
        } catch (_error) {
            return '';
        }
    }

    var searchInput = document.getElementById('heroSearchInput');
    var suggestionBox = document.getElementById('heroSearchSuggestions');
    var searchStatus = document.getElementById('heroSearchStatus');
    if (searchInput && suggestionBox && searchStatus) {
        var searchContainer = searchInput.closest('.hero-search-container')
            || searchInput.closest('.position-relative')
            || searchInput.parentElement;
        var debounceTimer;
        var loadingTimer;
        var requestController;

        function closeSuggestions() {
            if (requestController) {
                requestController.abort();
                requestController = null;
            }
            window.clearTimeout(loadingTimer);
            suggestionBox.hidden = true;
            suggestionBox.replaceChildren();
            searchInput.setAttribute('aria-expanded', 'false');
            searchStatus.textContent = '';
        }

        function showSuggestions(items) {
            suggestionBox.replaceChildren();
            var shown = 0;
            items.forEach(function (item) {
                var href = safeLink(item.url);
                if (!href) return;
                var link = document.createElement('a');
                link.href = href;
                link.setAttribute('role', 'option');
                link.id = 'hero-search-suggestion-' + shown;
                link.setAttribute('aria-selected', 'false');
                var title = document.createElement('span');
                title.className = 'd-block fw-semibold';
                title.textContent = item.title || '';
                var type = document.createElement('span');
                type.className = 'small text-secondary';
                type.textContent = [item.type, item.subtitle].filter(Boolean).join(' - ')
                    || 'Study material';
                link.append(title, type);
                suggestionBox.appendChild(link);
                shown += 1;
            });
            if (shown) {
                searchStatus.textContent = '';
            } else {
                searchStatus.textContent = 'No matching study materials found.';
                var empty = document.createElement('div');
                empty.className = 'small text-muted p-3';
                empty.setAttribute('role', 'status');
                empty.textContent = searchStatus.textContent;
                suggestionBox.appendChild(empty);
            }
            suggestionBox.hidden = false;
            searchInput.setAttribute('aria-expanded', 'true');
        }

        function setLoading() {
            suggestionBox.replaceChildren();
            for (var index = 0; index < 2; index += 1) {
                var row = document.createElement('div');
                row.className = 'studyhub-suggestion-skeleton';
                row.setAttribute('aria-hidden', 'true');
                var title = document.createElement('span');
                title.className = 'studyhub-skeleton studyhub-skeleton-line';
                var detail = document.createElement('span');
                detail.className = 'studyhub-skeleton studyhub-skeleton-line';
                row.append(title, detail);
                suggestionBox.appendChild(row);
            }
            suggestionBox.hidden = false;
            searchInput.setAttribute('aria-expanded', 'true');
            searchStatus.textContent = 'Searching for study materials.';
        }

        function showSuggestionError() {
            suggestionBox.replaceChildren();
            var message = document.createElement('p');
            message.className = 'small text-danger px-3 pt-3 mb-2';
            message.setAttribute('role', 'alert');
            message.textContent = 'Suggestions could not be loaded.';
            var retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'btn btn-sm btn-outline-primary mx-3 mb-3';
            retry.dataset.retrySuggestions = 'true';
            retry.textContent = 'Try again';
            suggestionBox.append(message, retry);
            suggestionBox.hidden = false;
            searchInput.setAttribute('aria-expanded', 'true');
            searchStatus.textContent = 'Suggestions could not be loaded.';
        }

        function loadSuggestions(query) {
            if (requestController) requestController.abort();
            window.clearTimeout(loadingTimer);
            requestController = new AbortController();
            var controller = requestController;
            var url = new URL(searchInput.dataset.suggestionsUrl, window.location.origin);
            url.searchParams.set('q', query);
            loadingTimer = window.setTimeout(setLoading, 120);
            fetch(url.href, {
                credentials: 'same-origin',
                headers: { 'Accept': 'application/json' },
                signal: controller.signal
            }).then(function (response) {
                if (!response.ok) throw new Error('Search suggestions unavailable');
                return response.json();
            }).then(function (data) {
                if (controller !== requestController) return;
                window.clearTimeout(loadingTimer);
                showSuggestions(data.suggestions || []);
            }).catch(function (error) {
                if (error.name === 'AbortError' || controller !== requestController) return;
                window.clearTimeout(loadingTimer);
                showSuggestionError();
            });
        }

        searchInput.addEventListener('input', function () {
            window.clearTimeout(debounceTimer);
            if (requestController) requestController.abort();
            window.clearTimeout(loadingTimer);
            var query = searchInput.value.trim();
            if (query.length < 2) {
                closeSuggestions();
                return;
            }
            debounceTimer = window.setTimeout(function () {
                loadSuggestions(query);
            }, 250);
        });

        suggestionBox.addEventListener('click', function (event) {
            var retry = event.target.closest('[data-retry-suggestions]');
            if (retry) loadSuggestions(searchInput.value.trim());
        });

        searchInput.addEventListener('keydown', function (event) {
            var links = suggestionBox.querySelectorAll('a[role="option"]');
            if (event.key === 'ArrowDown' && links.length) {
                event.preventDefault();
                links[0].focus();
            } else if (event.key === 'ArrowUp' && links.length) {
                event.preventDefault();
                links[links.length - 1].focus();
            } else if (event.key === 'Escape') {
                closeSuggestions();
            }
        });
        suggestionBox.addEventListener('keydown', function (event) {
            var links = Array.from(suggestionBox.querySelectorAll('a[role="option"]'));
            var index = links.indexOf(document.activeElement);
            if (event.key === 'ArrowDown' && links.length) {
                event.preventDefault();
                links[(index + 1) % links.length].focus();
            } else if (event.key === 'ArrowUp') {
                event.preventDefault();
                if (index <= 0) searchInput.focus();
                else links[index - 1].focus();
            } else if (event.key === 'Escape') {
                closeSuggestions();
                searchInput.focus();
            }
        });
        document.addEventListener('click', function (event) {
            if (!searchContainer || !(event.target instanceof Node) || !searchContainer.contains(event.target)) {
                closeSuggestions();
            }
        });
    }

    var searchForm = document.querySelector('[data-studyhub-ajax-search]');
    if (searchForm) {
        var resultGrid = document.getElementById('searchResultGrid');
        var resultSummary = document.getElementById('searchResultSummary');
        var resultStatus = document.getElementById('searchResultsStatus');
        var searchController;
        var searchLoadingTimer;

        function makeSkeletonCard() {
            var column = document.createElement('div');
            column.className = 'col-md-6 col-lg-4';
            column.setAttribute('aria-hidden', 'true');
            var card = document.createElement('div');
            card.className = 'card material-card studyhub-skeleton-card';
            var media = document.createElement('div');
            media.className = 'studyhub-skeleton studyhub-skeleton-media';
            var body = document.createElement('div');
            body.className = 'studyhub-skeleton-body';
            [
                'studyhub-skeleton studyhub-skeleton-title',
                'studyhub-skeleton studyhub-skeleton-copy',
                'studyhub-skeleton studyhub-skeleton-copy',
                'studyhub-skeleton studyhub-skeleton-footer'
            ].forEach(function (className) {
                var part = document.createElement('span');
                part.className = className;
                body.appendChild(part);
            });
            card.append(media, body);
            column.appendChild(card);
            return column;
        }

        function showSearchSkeletons() {
            resultGrid.replaceChildren();
            for (var index = 0; index < 6; index += 1) {
                resultGrid.appendChild(makeSkeletonCard());
            }
            resultGrid.setAttribute('aria-busy', 'true');
            resultStatus.textContent = 'Loading search results.';
        }

        function createMaterialCard(material) {
            var column = document.createElement('div');
            column.className = 'col-md-6 col-lg-4';
            var card = document.createElement('div');
            card.className = 'card material-card h-100';
            var header = document.createElement('div');
            header.className = 'card-doc-header';
            var pill = document.createElement('span');
            pill.className = 'doc-type-pill';
            pill.textContent = material.file_type || 'PDF';
            var metaBadge = document.createElement('span');
            metaBadge.className = 'doc-meta-badge';
            var eye = document.createElement('i');
            eye.className = 'fas fa-eye me-1';
            eye.setAttribute('aria-hidden', 'true');
            metaBadge.append(eye, document.createTextNode(
                String(Number(material.view_count) || 0) + ' views'
            ));
            header.append(pill, metaBadge);

            var body = document.createElement('div');
            body.className = 'card-body';
            var title = document.createElement('h5');
            title.className = 'card-title';
            title.textContent = material.title || 'Study material';
            var description = document.createElement('p');
            description.className = 'card-text';
            var text = String(material.description || '');
            description.textContent = text.length > 85
                ? text.slice(0, 85) + '...'
                : text;
            var footer = document.createElement('div');
            footer.className = 'card-footer-meta';
            var downloads = document.createElement('span');
            var dlIcon = document.createElement('i');
            dlIcon.className = 'fas fa-arrow-down-to-bracket me-1';
            dlIcon.setAttribute('aria-hidden', 'true');
            downloads.append(dlIcon, document.createTextNode(
                String(Number(material.download_count) || 0) + ' downloads'
            ));

            var viewLink = document.createElement('a');
            var materialId = Number(material.id);
            var href = searchForm.dataset.materialUrlTemplate.replace(/0$/, String(materialId));
            var safeHref = Number.isSafeInteger(materialId) && materialId > 0
                ? safeLink(href)
                : '';
            viewLink.className = 'btn btn-outline-primary btn-sm';
            viewLink.textContent = 'View';
            if (safeHref) viewLink.href = safeHref;
            else viewLink.removeAttribute('href');
            footer.append(downloads, viewLink);
            body.append(title, description, footer);
            card.append(header, body);
            column.appendChild(card);
            return column;
        }

        function showSearchEmptyState() {
            var empty = document.createElement('div');
            empty.className = 'col-12 text-center py-5';
            var icon = document.createElement('i');
            icon.className = 'fas fa-search fs-1 text-muted mb-3';
            icon.setAttribute('aria-hidden', 'true');
            var message = document.createElement('p');
            message.className = 'text-muted';
            message.textContent = 'No materials found matching your criteria.';
            empty.append(icon, message);
            resultGrid.replaceChildren(empty);
        }

        function showSearchError() {
            var error = document.createElement('div');
            error.className = 'col-12 text-center py-5';
            error.setAttribute('role', 'alert');
            var message = document.createElement('p');
            message.className = 'text-danger';
            message.textContent = 'Search results could not be loaded.';
            var retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'btn btn-outline-primary btn-sm';
            retry.textContent = 'Try again';
            retry.addEventListener('click', runSearch);
            error.append(message, retry);
            resultGrid.replaceChildren(error);
            resultStatus.textContent = 'Search results could not be loaded.';
        }

        function runSearch(event) {
            if (event) event.preventDefault();
            if (searchController) searchController.abort();
            window.clearTimeout(searchLoadingTimer);

            var formValues = new FormData(searchForm);
            var parameters = new URLSearchParams();
            formValues.forEach(function (value, key) {
                if (String(value).trim()) parameters.set(key, String(value).trim());
            });
            if (parameters.get('sort') === 'popular') {
                parameters.set('sort', 'most_viewed');
            } else if (parameters.get('sort') === 'downloads') {
                parameters.set('sort', 'most_downloaded');
            }
            parameters.set('page', '1');

            var controller = new AbortController();
            searchController = controller;
            resultStatus.textContent = 'Loading search results.';
            searchLoadingTimer = window.setTimeout(showSearchSkeletons, 120);
            var url = new URL(searchForm.dataset.apiUrl, window.location.origin);
            url.search = parameters.toString();
            fetch(url.href, {
                credentials: 'same-origin',
                headers: { 'Accept': 'application/json' },
                signal: controller.signal
            }).then(function (response) {
                if (!response.ok) throw new Error('Search results unavailable');
                return response.json();
            }).then(function (data) {
                if (controller !== searchController) return;
                window.clearTimeout(searchLoadingTimer);
                var materials = Array.isArray(data.materials) ? data.materials : [];
                if (materials.length) {
                    resultGrid.replaceChildren.apply(
                        resultGrid,
                        materials.map(createMaterialCard)
                    );
                } else {
                    showSearchEmptyState();
                }
                resultGrid.setAttribute('aria-busy', 'false');
                var query = parameters.get('q');
                resultSummary.textContent = query
                    ? 'Results for "' + query + '" - ' + (Number(data.total) || 0) + ' found'
                    : 'Showing all materials - ' + (Number(data.total) || 0) + ' found';
                resultStatus.textContent = (Number(data.total) || 0) + ' search results loaded.';
                var pageUrl = new URL(searchForm.action, window.location.origin);
                pageUrl.search = parameters.toString();
                pageUrl.searchParams.delete('page');
                pageUrl.searchParams.delete('sort');
                if (formValues.get('sort')) {
                    pageUrl.searchParams.set('sort', formValues.get('sort'));
                }
                window.history.replaceState(null, '', pageUrl.pathname + pageUrl.search);
            }).catch(function (error) {
                if (error.name === 'AbortError' || controller !== searchController) return;
                window.clearTimeout(searchLoadingTimer);
                resultGrid.setAttribute('aria-busy', 'false');
                showSearchError();
            });
        }

        searchForm.addEventListener('submit', runSearch);
        window.addEventListener('popstate', function () {
            var query = new URLSearchParams(window.location.search);
            Array.prototype.forEach.call(searchForm.elements, function (field) {
                if (field.name) {
                    field.value = query.get(field.name)
                        || (field.name === 'sort' ? 'latest' : '');
                }
            });
            runSearch();
        });
    }

    var notificationWidget = document.getElementById('notificationWidget');
    if (notificationWidget) {
        var notificationList = document.getElementById('notificationList');
        var countBadge = document.getElementById('notificationCount');
        var pollTimer;
        var notificationLoadingTimer;
        var notificationRequestPending = false;
        var socket;

        function updateCount(count) {
            var value = Number(count) || 0;
            countBadge.textContent = value > 99 ? '99+' : String(value);
            countBadge.hidden = value === 0;
            var bell = document.getElementById('notificationBell');
            if (bell) bell.setAttribute('aria-label', value ? value + ' unread notifications' : 'Notifications');
            var inboxPill = document.getElementById('inboxUnreadPill');
            if (inboxPill) inboxPill.textContent = value + ' Unread';
        }

        function detailUrlFor(id) {
            var tpl = notificationWidget.dataset.detailUrlTpl || '/notifications/0';
            return tpl.replace(/\/0$/, '/' + encodeURIComponent(String(id)));
        }

        function notificationNode(item) {
            var container = document.createElement('div');
            container.className = 'notification-entry px-3 py-2 border-bottom' + (item.is_read ? '' : ' unread');
            container.dataset.notificationId = String(item.id);
            var heading = document.createElement('a');
            heading.className = 'd-block small fw-semibold text-reset text-decoration-none';
            heading.href = detailUrlFor(item.id);
            heading.textContent = item.title || 'Notification';
            var message = document.createElement('span');
            message.className = 'd-block small text-secondary';
            message.textContent = item.message || '';
            var time = document.createElement('time');
            time.className = 'd-block small text-muted';
            time.textContent = item.created_at || '';
            container.append(heading, message, time);
            var actionsRow = document.createElement('div');
            actionsRow.className = 'd-flex align-items-center gap-3 mt-1';
            var detailLink = document.createElement('a');
            detailLink.className = 'small text-decoration-none';
            detailLink.href = detailUrlFor(item.id);
            detailLink.textContent = 'View details';
            actionsRow.appendChild(detailLink);
            if (!item.is_read) {
                var markButton = document.createElement('button');
                markButton.type = 'button';
                markButton.className = 'btn btn-sm btn-link p-0';
                markButton.dataset.markNotification = String(item.id);
                markButton.textContent = 'Mark read';
                actionsRow.appendChild(markButton);
            }
            container.appendChild(actionsRow);
            return container;
        }

        function renderNotifications(items) {
            notificationList.replaceChildren();
            notificationList.dataset.loaded = 'true';
            notificationList.setAttribute('aria-busy', 'false');
            if (!items.length) {
                var empty = document.createElement('p');
                empty.className = 'text-muted small p-3 mb-0';
                empty.textContent = 'You have no notifications yet.';
                notificationList.appendChild(empty);
                return;
            }
            items.forEach(function (item) {
                notificationList.appendChild(notificationNode(item));
            });
        }

        function renderNotificationError() {
            notificationList.setAttribute('aria-busy', 'false');
            if (notificationList.dataset.loaded === 'true') return;
            notificationList.replaceChildren();
            var wrapper = document.createElement('div');
            wrapper.className = 'p-3';
            var message = document.createElement('p');
            message.className = 'text-danger small mb-2';
            message.textContent = 'Notifications could not be loaded.';
            var retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'btn btn-sm btn-outline-primary';
            retry.textContent = 'Try again';
            retry.addEventListener('click', refreshNotifications);
            wrapper.append(message, retry);
            notificationList.appendChild(wrapper);
        }

        function showNotificationSkeletons() {
            if (notificationList.dataset.loaded === 'true') return;
            notificationList.replaceChildren();
            for (var index = 0; index < 2; index += 1) {
                var row = document.createElement('div');
                row.className = 'studyhub-skeleton-notification';
                row.setAttribute('aria-hidden', 'true');
                var title = document.createElement('span');
                title.className = 'studyhub-skeleton studyhub-skeleton-line';
                var message = document.createElement('span');
                message.className = 'studyhub-skeleton studyhub-skeleton-line';
                row.append(title, message);
                notificationList.appendChild(row);
            }
        }

        function refreshNotifications() {
            if (notificationRequestPending) return;
            notificationRequestPending = true;
            if (notificationList.dataset.loaded !== 'true') {
                notificationList.setAttribute('aria-busy', 'true');
                notificationLoadingTimer = window.setTimeout(
                    showNotificationSkeletons,
                    120
                );
            }
            fetch(notificationWidget.dataset.notificationsUrl, {
                credentials: 'same-origin',
                headers: { 'Accept': 'application/json' }
            }).then(function (response) {
                if (!response.ok) throw new Error('Notifications unavailable');
                return response.json();
            }).then(function (data) {
                window.clearTimeout(notificationLoadingTimer);
                renderNotifications(data.notifications || []);
                updateCount(data.unread_count);
                var status = document.getElementById('notificationStatus');
                if (status) status.textContent = '';
            }).catch(function () {
                window.clearTimeout(notificationLoadingTimer);
                var status = document.getElementById('notificationStatus');
                if (status) status.textContent = 'Notifications could not be loaded. Please try again.';
                renderNotificationError();
            }).then(function () {
                notificationRequestPending = false;
            });
        }

        function startPolling() {
            if (!pollTimer) pollTimer = window.setInterval(refreshNotifications, 60000);
        }

        function stopPolling() {
            if (pollTimer) {
                window.clearInterval(pollTimer);
                pollTimer = null;
            }
        }

        function postNotificationAction(tpl, id, fallbackSuffix) {
            var url = (tpl || fallbackSuffix).replace(/0\/(read|unread|delete)$/, encodeURIComponent(id) + '/$1');
            return fetch(url, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': csrfToken(),
                    'Accept': 'application/json'
                },
                body: '{}'
            }).then(function (response) {
                if (!response.ok) throw new Error('Could not update notification');
                return response.json();
            });
        }

        function markRead(id) {
            return postNotificationAction(notificationWidget.dataset.markReadUrl, id, '/api/notifications/0/read');
        }

        function markUnread(id) {
            return postNotificationAction(notificationWidget.dataset.markUnreadUrl, id, '/api/notifications/0/unread');
        }

        function deleteNotificationItem(id) {
            return postNotificationAction(notificationWidget.dataset.deleteUrl, id, '/api/notifications/0/delete');
        }

        function setCardReadVisual(entry, isRead) {
            if (!entry) return;
            var id = entry.dataset.notificationId;
            entry.classList.toggle('unread', !isRead);
            entry.classList.toggle('bg-primary', !isRead);
            entry.classList.toggle('bg-opacity-10', !isRead);
            var dot = entry.querySelector('[data-unread-dot]');
            if (isRead && dot) dot.remove();
            var badge = entry.querySelector('[data-status-badge]') || entry.querySelector('.badge');
            if (badge) {
                badge.className = isRead
                    ? 'badge bg-secondary bg-opacity-10 text-secondary border border-secondary-subtle font-mono'
                    : 'badge bg-primary bg-opacity-10 text-primary-custom border border-primary-subtle font-mono';
                badge.textContent = isRead ? 'Read' : 'Unread';
            }
            var readBtn = entry.querySelector('[data-mark-notification]');
            var unreadBtn = entry.querySelector('[data-mark-unread]');
            if (isRead && readBtn) {
                readBtn.removeAttribute('data-mark-notification');
                readBtn.setAttribute('data-mark-unread', id);
                readBtn.textContent = 'Mark unread';
            } else if (!isRead && unreadBtn) {
                unreadBtn.removeAttribute('data-mark-unread');
                unreadBtn.setAttribute('data-mark-notification', id);
                unreadBtn.textContent = 'Mark read';
            }
        }

        notificationWidget.addEventListener('click', function (event) {
            var button = event.target.closest('[data-mark-notification]');
            if (!button) return;
            markRead(button.dataset.markNotification).then(function (data) {
                if (typeof data.unread_count === 'number') updateCount(data.unread_count);
                refreshNotifications();
            }).catch(function () {
                var status = document.getElementById('notificationStatus');
                if (status) status.textContent = 'The notification could not be marked as read.';
            });
        });
        notificationWidget.addEventListener('shown.bs.dropdown', refreshNotifications);

        var inboxHistory = document.getElementById('notificationHistory');
        if (inboxHistory) {
            inboxHistory.addEventListener('click', function (event) {
                var readBtn = event.target.closest('[data-mark-notification]');
                if (readBtn) {
                    var rid = readBtn.dataset.markNotification;
                    markRead(rid).then(function (data) {
                        setCardReadVisual(readBtn.closest('.notification-entry'), true);
                        if (typeof data.unread_count === 'number') updateCount(data.unread_count);
                        refreshNotifications();
                    }).catch(function () {
                        var status = document.getElementById('notificationStatus');
                        if (status) status.textContent = 'The notification could not be marked as read.';
                    });
                    return;
                }
                var unreadBtn = event.target.closest('[data-mark-unread]');
                if (unreadBtn) {
                    var uid = unreadBtn.dataset.markUnread;
                    markUnread(uid).then(function (data) {
                        setCardReadVisual(unreadBtn.closest('.notification-entry'), false);
                        if (typeof data.unread_count === 'number') updateCount(data.unread_count);
                        refreshNotifications();
                    }).catch(function () {
                        var status = document.getElementById('notificationStatus');
                        if (status) status.textContent = 'Could not mark notification as unread.';
                    });
                    return;
                }
                var delBtn = event.target.closest('[data-delete-notification]');
                if (delBtn) {
                    var did = delBtn.dataset.deleteNotification;
                    deleteNotificationItem(did).then(function (data) {
                        var entry = delBtn.closest('.notification-entry');
                        if (entry) entry.remove();
                        if (typeof data.unread_count === 'number') updateCount(data.unread_count);
                        refreshNotifications();
                    }).catch(function () {
                        var status = document.getElementById('notificationStatus');
                        if (status) status.textContent = 'Could not delete notification.';
                    });
                }
            });
        }

        document.querySelectorAll('#markAllNotificationsRead').forEach(function (button) {
            button.addEventListener('click', function () {
                if (button.dataset.confirmMarkAll === 'true' && typeof window.confirm === 'function') {
                    if (!window.confirm('Mark all unread notifications in your inbox as read?')) return;
                }
                fetch(notificationWidget.dataset.markAllUrl, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': csrfToken(),
                        'Accept': 'application/json'
                    },
                    body: '{}'
                }).then(function (response) {
                    if (!response.ok) throw new Error('Could not update notifications');
                    return response.json();
                }).then(function () {
                    document.querySelectorAll('#notificationHistory .notification-entry').forEach(function (entry) {
                        setCardReadVisual(entry, true);
                    });
                    updateCount(0);
                    refreshNotifications();
                }).catch(function () {
                    var status = document.getElementById('notificationStatus');
                    if (status) status.textContent = 'The notifications could not be marked as read.';
                });
            });
        });

        var detailUnreadBtn = document.getElementById('detailMarkUnreadBtn');
        if (detailUnreadBtn) {
            detailUnreadBtn.addEventListener('click', function () {
                markUnread(detailUnreadBtn.dataset.detailUnread).then(function (data) {
                    var badge = document.getElementById('detailReadBadge');
                    if (badge) {
                        badge.className = 'badge bg-primary bg-opacity-10 text-primary-custom border border-primary-subtle font-mono';
                        badge.textContent = 'Unread';
                    }
                    var st = document.getElementById('detailActionStatus');
                    if (st) st.textContent = 'Notification marked as unread.';
                    if (typeof data.unread_count === 'number') updateCount(data.unread_count);
                    refreshNotifications();
                }).catch(function () {});
            });
        }

        var detailDeleteBtn = document.getElementById('detailDeleteBtn');
        if (detailDeleteBtn) {
            detailDeleteBtn.addEventListener('click', function () {
                deleteNotificationItem(detailDeleteBtn.dataset.detailDelete).then(function () {
                    window.location.href = detailDeleteBtn.dataset.redirectUrl || '/notifications';
                }).catch(function () {});
            });
        }

        var userLangSelect = document.getElementById('userPushLanguageSelect');
        if (userLangSelect && userLangSelect.dataset.languageUrl) {
            userLangSelect.addEventListener('change', function () {
                fetch(userLangSelect.dataset.languageUrl, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': csrfToken(),
                        'Accept': 'application/json'
                    },
                    body: JSON.stringify({ language: userLangSelect.value })
                }).then(function (r) { return r.json(); }).then(function (d) {
                    var st = document.getElementById('notificationStatus');
                    if (st && d && d.success) {
                        st.className = 'text-success small font-mono mb-3';
                        st.textContent = 'Notification language saved.';
                    }
                }).catch(function () {});
            });
        }

        refreshNotifications();
        if (!socket && typeof window.io === 'function') {
            try {
                socket = window.io({
                    withCredentials: true,
                    transports: ['websocket'],
                    reconnection: true,
                    reconnectionAttempts: 5,
                    reconnectionDelay: 2000,
                    reconnectionDelayMax: 15000,
                    timeout: 15000
                });
                socket.on('connect', stopPolling);
                socket.on('disconnect', startPolling);
                socket.on('connect_error', startPolling);
                socket.on('reconnect_failed', startPolling);
                socket.on('notification:new', refreshNotifications);
                socket.on('notification:updated', function (ev) {
                    if (ev && typeof ev.unread_count === 'number') {
                        updateCount(ev.unread_count);
                    }
                    if (ev && ev.notification_id && inboxHistory) {
                        var entry = inboxHistory.querySelector('[data-notification-id="' + ev.notification_id + '"]');
                        if (ev.action === 'read') setCardReadVisual(entry, true);
                        else if (ev.action === 'unread') setCardReadVisual(entry, false);
                        else if (ev.action === 'deleted' && entry) entry.remove();
                    } else if (ev && ev.action === 'read_all' && inboxHistory) {
                        inboxHistory.querySelectorAll('.notification-entry').forEach(function (entry) {
                            setCardReadVisual(entry, true);
                        });
                    }
                    refreshNotifications();
                });
                window.setTimeout(function () {
                    if (!socket.connected) startPolling();
                }, 5000);
            } catch (_error) {
                startPolling();
            }
        } else {
            startPolling();
        }
    }

    function initCookieConsent() {
        if (!document.body || document.body.dataset.cookieConsentInitialized === 'true') {
            return;
        }
        document.body.dataset.cookieConsentInitialized = 'true';

        var consentUrl = document.body.dataset.cookieConsentUrl;
        var bannerEl = document.getElementById('cookieConsentBanner');
        var cookieModalElement = document.getElementById('cookieSettingsModal');
        var consentSaved = false;
        var fallbackBackdrop = null;

        function getCookieModal() {
            if (!cookieModalElement || !window.bootstrap || !window.bootstrap.Modal) {
                return null;
            }
            return window.bootstrap.Modal.getOrCreateInstance(cookieModalElement);
        }

        function setBannerHiddenForModal(hidden) {
            if (!bannerEl || consentSaved) return;
            if (hidden) {
                bannerEl.classList.add('d-none');
            } else {
                bannerEl.classList.remove('d-none');
            }
        }

        if (cookieModalElement) {
            cookieModalElement.addEventListener('show.bs.modal', function () {
                setBannerHiddenForModal(true);
            });
            cookieModalElement.addEventListener('hide.bs.modal', function () {
                if (document.activeElement && cookieModalElement.contains(document.activeElement)) {
                    document.activeElement.blur();
                }
            });
            cookieModalElement.addEventListener('hidden.bs.modal', function () {
                setBannerHiddenForModal(false);
            });
        }

        function openCookieModal() {
            if (!cookieModalElement) return;
            setBannerHiddenForModal(true);
            var modal = getCookieModal();
            if (modal) {
                modal.show();
                return;
            }
            cookieModalElement.style.display = 'block';
            cookieModalElement.classList.add('show');
            cookieModalElement.removeAttribute('aria-hidden');
            cookieModalElement.setAttribute('aria-modal', 'true');
            document.body.classList.add('modal-open');
            if (!fallbackBackdrop) {
                fallbackBackdrop = document.createElement('div');
                fallbackBackdrop.className = 'modal-backdrop fade show';
                fallbackBackdrop.addEventListener('click', closeCookieModal);
                document.body.appendChild(fallbackBackdrop);
            }
        }

        function closeCookieModal() {
            if (!cookieModalElement) return;
            if (document.activeElement && cookieModalElement.contains(document.activeElement)) {
                document.activeElement.blur();
            }
            var modal = getCookieModal();
            if (modal) {
                modal.hide();
            }
            cookieModalElement.classList.remove('show');
            cookieModalElement.style.display = 'none';
            cookieModalElement.setAttribute('aria-hidden', 'true');
            cookieModalElement.removeAttribute('aria-modal');
            document.body.classList.remove('modal-open');
            if (fallbackBackdrop) {
                fallbackBackdrop.remove();
                fallbackBackdrop = null;
            }
            setBannerHiddenForModal(false);
        }

        if (cookieModalElement) {
            cookieModalElement.querySelectorAll('[data-bs-dismiss="modal"]').forEach(function (dismissBtn) {
                dismissBtn.addEventListener('click', function () {
                    if (!getCookieModal()) {
                        closeCookieModal();
                    }
                });
            });
        }

        document.querySelectorAll('[data-cookie-settings]').forEach(function (btn) {
            btn.addEventListener('click', function () {
                openCookieModal();
            });
        });

        document.querySelectorAll('a[href="#cookie-settings"]').forEach(function (link) {
            link.addEventListener('click', function (event) {
                event.preventDefault();
                openCookieModal();
            });
        });

        function hasInProgressFormState() {
            if (document.querySelector('#otpSection.active, .session-conflict')) {
                return true;
            }
            var fields = document.querySelectorAll('form input[type="email"], form input[type="text"], form input[type="password"], form textarea');
            for (var i = 0; i < fields.length; i += 1) {
                if (fields[i].value && fields[i].value.trim().length > 0) {
                    return true;
                }
            }
            return false;
        }

        function saveConsent(choice, preferences) {
            if (!consentUrl) return;
            var body = document.body;
            var token = csrfToken();
            fetch(consentUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': token,
                    'Accept': 'application/json'
                },
                body: JSON.stringify({ choice: choice, preferences: preferences })
            }).then(function (response) {
                if (!response.ok) throw new Error('Consent could not be saved');
                return response.json();
            }).then(function () {
                consentSaved = true;
                var consentStatus = document.getElementById('cookieConsentStatus');
                var settingsStatus = document.getElementById('cookieSettingsStatus');
                if (consentStatus) consentStatus.textContent = '';
                if (settingsStatus) settingsStatus.textContent = '';
                body.dataset.preferencesEnabled = preferences ? 'true' : 'false';
                if (preferences) {
                    localStorage.setItem('darkMode', String(body.classList.contains('dark-mode')));
                } else {
                    localStorage.removeItem('darkMode');
                    body.classList.remove('dark-mode');
                    document.documentElement.setAttribute('data-bs-theme', 'light');
                }
                var prefCheckbox = document.getElementById('preferenceCookies');
                if (prefCheckbox) {
                    prefCheckbox.checked = Boolean(preferences);
                }
                closeCookieModal();
                if (bannerEl) {
                    bannerEl.remove();
                    bannerEl = null;
                }
                if (!hasInProgressFormState()) {
                    window.location.reload();
                }
            }).catch(function () {
                var status = document.getElementById('cookieSettingsStatus') ||
                    document.getElementById('cookieConsentStatus');
                if (status) status.textContent = 'Your choice could not be saved. Please try again.';
            });
        }

        document.querySelectorAll('[data-cookie-choice]').forEach(function (button) {
            button.addEventListener('click', function () {
                var accepts = button.dataset.cookieChoice === 'accept';
                saveConsent(button.dataset.cookieChoice, accepts);
            });
        });

        var saveCookieSettings = document.getElementById('saveCookieSettings');
        if (saveCookieSettings) {
            saveCookieSettings.addEventListener('click', function () {
                var prefCheckbox = document.getElementById('preferenceCookies');
                var preferences = prefCheckbox ? Boolean(prefCheckbox.checked) : false;
                saveConsent('settings', preferences);
            });
        }
    }

    function initFlashAlerts() {
        if (!document.body || document.body.dataset.flashAlertsInitialized === 'true') {
            return;
        }
        document.body.dataset.flashAlertsInitialized = 'true';

        var alertTimers = [];

        function isAlertClosingOrClosed(el) {
            return !el
                || !el.isConnected
                || el.dataset.studyhubAlertClosing === 'true'
                || el.dataset.studyhubAlertCloseStarted === 'true'
                || el.dataset.studyhubAlertClosed === 'true';
        }

        function clearAlertTimer(el) {
            if (el && el._studyhubAutoTimer) {
                window.clearTimeout(el._studyhubAutoTimer);
                el._studyhubAutoTimer = null;
            }
        }

        function closeAlertSafely(el) {
            if (isAlertClosingOrClosed(el)) {
                return;
            }
            if (window.bootstrap && window.bootstrap.Alert) {
                var instance = window.bootstrap.Alert.getOrCreateInstance(el);
                if (instance && instance._element && instance._element.isConnected) {
                    instance.close();
                    return;
                }
            }
            clearAlertTimer(el);
            el.dataset.studyhubAlertClosing = 'true';
            el.dataset.studyhubAlertClosed = 'true';
            el.remove();
        }

        function handleDismissClick(event) {
            var target = event.target && event.target.nodeType === 1 ? event.target : null;
            var dismissBtn = target && typeof target.closest === 'function'
                ? target.closest('[data-bs-dismiss="alert"]')
                : null;
            if (!dismissBtn) {
                return;
            }
            var alertEl = dismissBtn.closest('.alert');
            if (!alertEl) {
                return;
            }
            if (isAlertClosingOrClosed(alertEl)) {
                event.preventDefault();
                event.stopImmediatePropagation();
                return;
            }
            clearAlertTimer(alertEl);
            alertEl.dataset.studyhubAlertClosing = 'true';
            dismissBtn.setAttribute('aria-disabled', 'true');
            if (!window.bootstrap || !window.bootstrap.Alert) {
                event.preventDefault();
                alertEl.dataset.studyhubAlertClosed = 'true';
                alertEl.remove();
            }
        }

        if (typeof window.addEventListener === 'function') {
            window.addEventListener('click', handleDismissClick, true);
            window.addEventListener('pagehide', function () {
                while (alertTimers.length) {
                    window.clearTimeout(alertTimers.pop());
                }
            });
        }

        document.addEventListener('close.bs.alert', function (event) {
            var alertEl = event.target && event.target.nodeType === 1 ? event.target : null;
            if (!alertEl) {
                return;
            }
            if (alertEl.dataset.studyhubAlertCloseStarted === 'true' || !alertEl.isConnected) {
                event.preventDefault();
                return;
            }
            clearAlertTimer(alertEl);
            alertEl.dataset.studyhubAlertCloseStarted = 'true';
            alertEl.dataset.studyhubAlertClosing = 'true';
        });

        document.addEventListener('closed.bs.alert', function (event) {
            var alertEl = event.target && event.target.nodeType === 1 ? event.target : null;
            if (alertEl) {
                clearAlertTimer(alertEl);
                alertEl.dataset.studyhubAlertClosed = 'true';
            }
        });

        function setupFlashAlerts() {
            document.querySelectorAll('.flash-container .alert').forEach(function (el) {
                if (el.dataset.studyhubAlertReady === 'true' || !el.isConnected) {
                    return;
                }
                el.dataset.studyhubAlertReady = 'true';
                if (window.bootstrap && window.bootstrap.Alert) {
                    window.bootstrap.Alert.getOrCreateInstance(el);
                }
                var timerId = window.setTimeout(function () {
                    el._studyhubAutoTimer = null;
                    closeAlertSafely(el);
                }, 5000);
                el._studyhubAutoTimer = timerId;
                alertTimers.push(timerId);
            });
        }

        setupFlashAlerts();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () {
            initCookieConsent();
            initFlashAlerts();
        });
    } else {
        initCookieConsent();
        initFlashAlerts();
    }
    function activateAvatarFallback(img) {
        if (!img || img.tagName !== 'IMG') {
            return;
        }
        var isAvatar = img.hasAttribute('data-avatar-img')
            || Boolean(img.closest('.studyhub-bottom-nav__profile-avatar'));
        if (!isAvatar) {
            return;
        }
        img.classList.add('d-none');
        var container = img.parentElement;
        var fallback = container ? container.querySelector('[data-avatar-fallback]') : null;
        if (fallback) {
            fallback.classList.remove('d-none');
        }
    }

    document.addEventListener('error', function (event) {
        activateAvatarFallback(event.target);
    }, true);

    document.querySelectorAll('img[data-avatar-img], .studyhub-bottom-nav__profile-avatar img').forEach(function (img) {
        if (img.complete && img.naturalWidth === 0) {
            activateAvatarFallback(img);
        }
    });
})();
