/*
Dashboard rendering and refresh logic (Phase 6).

Reads exclusively through the centralized API layer (frontend/static/js/api.js).
Never uses innerHTML with data returned by the backend - event messages,
providers, and every other API-supplied string are inserted with
textContent only, since Windows event log content is external,
untrusted text.
*/

const CLASS_COLORS = {
    Normal: "#34d399",
    Suspicious: "#fbbf24",
    Critical: "#f87171",
};
const FALLBACK_CHART_COLORS = ["#22d3ee", "#a78bfa", "#f472b6", "#38bdf8"];

const chartInstances = {};
let isRefreshing = false;

/* ---------- auto-refresh (dynamic/live monitoring) ----------
   Polling, not a persistent connection (SSE/WebSocket): the Flask dev
   server this project runs is single-threaded, and polling reuses every
   existing endpoint/response shape unchanged. loadDashboard() already
   guards against overlapping calls via isRefreshing above, so a tick
   that fires while a previous refresh is still in flight is safely
   skipped rather than queued. */
const AUTO_REFRESH_INTERVAL_MS = 5000; // 5 seconds
let autoRefreshTimer = null;
let autoRefreshActive = false;

/* ---------- incremental event updates & collector status ----------
   hasLoadedOnce/lastSeenEventId let loadDashboard() tell a first load
   (or a load after the table has no established baseline yet) apart
   from a routine auto-refresh tick: only the latter asks the API for
   events newer than the highest id already on screen (after_id) and
   prepends just those, instead of re-rendering the whole table on
   every poll. The collector's own status (is it actually running right
   now - see backend/status.py) is polled on the same timer/interval as
   everything else, so no second timer is introduced. */
let hasLoadedOnce = false;
let lastSeenEventId = null;
const MAX_EVENT_ROWS = 10;
const LIVE_FEED_MAX_ITEMS = 5;
const liveActivityFeed = [];

/* ---------- small DOM/formatting helpers ---------- */

function el(tag, options = {}) {
    const node = document.createElement(tag);
    if (options.text !== undefined) node.textContent = options.text;
    if (options.className) node.className = options.className;
    if (options.attrs) {
        Object.entries(options.attrs).forEach(([key, value]) => node.setAttribute(key, value));
    }
    return node;
}

function formatNumber(value) {
    return typeof value === "number" ? value.toLocaleString() : "—";
}

function formatTimestamp(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleString();
}

function truncateText(text, max) {
    if (!text) return "";
    return text.length > max ? `${text.slice(0, max)}…` : text;
}

function levelBadgeClass(level) {
    switch (level) {
        case "Error":
        case "Audit Failure":
            return "badge-critical";
        case "Warning":
            return "badge-suspicious";
        case "Information":
        case "Audit Success":
            return "badge-normal";
        default:
            return "badge-neutral";
    }
}

function classBadgeClass(className) {
    switch (className) {
        case "Critical":
            return "badge-critical";
        case "Suspicious":
            return "badge-suspicious";
        case "Normal":
            return "badge-normal";
        default:
            return "badge-neutral";
    }
}

function colorForClass(name, index) {
    return CLASS_COLORS[name] || FALLBACK_CHART_COLORS[index % FALLBACK_CHART_COLORS.length];
}

/* ---------- header: status, last-refreshed, error banner ---------- */

function setStatus(isOnline) {
    const pill = document.getElementById("status-indicator");
    const text = document.getElementById("status-text");
    pill.classList.remove("status-online", "status-offline", "status-unknown");
    pill.classList.add(isOnline ? "status-online" : "status-offline");
    text.textContent = isOnline ? "Online" : "Offline";
}

/* ---------- collector/scheduler status (genuine process state) ---------- */

const COLLECTOR_STATE_LABELS = {
    running: "Running", stopped: "Stopped", error: "Error",
    stale: "Stale", unknown: "Unknown",
};

function renderCollectorStatus(status) {
    const pill = document.getElementById("collector-status-indicator");
    const text = document.getElementById("collector-status-text");
    const state = (status && status.state) || "unknown";

    pill.classList.remove(
        "collector-state-running", "collector-state-stopped",
        "collector-state-error", "collector-state-stale", "collector-state-unknown",
    );
    pill.classList.add(`collector-state-${state}`);
    text.textContent = COLLECTOR_STATE_LABELS[state] || "Unknown";

    document.getElementById("collector-last-success").textContent =
        formatTimestamp(status && status.last_success_at);
    document.getElementById("collector-last-attempt").textContent =
        formatTimestamp(status && status.last_attempt_at);
    document.getElementById("collector-interval").textContent =
        status && typeof status.interval_seconds === "number"
            ? `${status.interval_seconds}s` : "—";

    const eventsLastCycleEl = document.getElementById("collector-events-last-cycle");
    eventsLastCycleEl.textContent = (status && typeof status.events_collected_last_cycle === "number")
        ? formatNumber(status.events_collected_last_cycle) : "—";

    const detailEl = document.getElementById("collector-detail");
    const detailParts = [];
    if (status && status.detail) detailParts.push(status.detail);
    if (status && status.last_cycle_status === "error" && status.last_error) {
        detailParts.push(`Last cycle error: ${status.last_error}`);
    }
    if (detailParts.length > 0) {
        detailEl.hidden = false;
        detailEl.textContent = detailParts.join(" ");
    } else {
        detailEl.hidden = true;
        detailEl.textContent = "";
    }
}

function renderCollectorStatusUnavailable(message) {
    const pill = document.getElementById("collector-status-indicator");
    const text = document.getElementById("collector-status-text");
    pill.classList.remove(
        "collector-state-running", "collector-state-stopped",
        "collector-state-error", "collector-state-stale", "collector-state-unknown",
    );
    pill.classList.add("collector-state-unknown");
    text.textContent = "Unknown";

    const detailEl = document.getElementById("collector-detail");
    detailEl.hidden = false;
    detailEl.textContent = message || "Collector status could not be retrieved.";
}

function updateLastRefreshed() {
    const autoStatus = autoRefreshActive ? "Auto-refresh: on" : "Auto-refresh: paused";
    document.getElementById("last-refreshed").textContent =
        `Last updated: ${new Date().toLocaleTimeString()} · ${autoStatus}`;
}

function startAutoRefresh() {
    if (autoRefreshTimer !== null) return;
    autoRefreshActive = true;
    autoRefreshTimer = setInterval(loadDashboard, AUTO_REFRESH_INTERVAL_MS);
}

function stopAutoRefresh() {
    if (autoRefreshTimer !== null) {
        clearInterval(autoRefreshTimer);
        autoRefreshTimer = null;
    }
    autoRefreshActive = false;
}

function showGlobalError(message) {
    document.getElementById("global-error-text").textContent = message || GENERIC_ERROR_MESSAGE;
    document.getElementById("global-error").hidden = false;
}

function hideGlobalError() {
    document.getElementById("global-error").hidden = true;
}

/* ---------- summary cards ---------- */

const SUMMARY_CARD_IDS = [
    "summary-total-events", "summary-total-anomalies",
    "summary-anomaly-percentage", "summary-total-classified",
];

function setSummaryLoading(isLoading) {
    SUMMARY_CARD_IDS.forEach((id) => {
        document.getElementById(id).closest(".summary-card").classList.toggle("is-loading", isLoading);
    });
}

function renderSummaryCards(summary) {
    document.getElementById("summary-total-events").textContent = formatNumber(summary.total_events);
    document.getElementById("summary-total-anomalies").textContent = formatNumber(summary.total_anomalies);
    document.getElementById("summary-anomaly-percentage").textContent =
        typeof summary.anomaly_percentage === "number" ? `${summary.anomaly_percentage.toFixed(1)}%` : "—";
    document.getElementById("summary-total-classified").textContent =
        formatNumber(summary.total_classified_events);
}

/* ---------- charts (created once, updated in place on refresh) ---------- */

function renderLineChart(canvasId, labels, data, seriesLabel) {
    const existing = chartInstances[canvasId];
    if (existing) {
        existing.data.labels = labels;
        existing.data.datasets[0].data = data;
        existing.data.datasets[0].label = seriesLabel;
        existing.update();
        return;
    }
    const ctx = document.getElementById(canvasId).getContext("2d");
    chartInstances[canvasId] = new Chart(ctx, {
        type: "line",
        data: {
            labels,
            datasets: [{
                label: seriesLabel,
                data,
                borderColor: "#22d3ee",
                backgroundColor: "rgba(34, 211, 238, 0.15)",
                fill: true,
                tension: 0.25,
                pointRadius: 3,
            }],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
                x: { ticks: { color: "#94a3b8" }, grid: { color: "rgba(255,255,255,0.06)" } },
                y: { beginAtZero: true, ticks: { color: "#94a3b8", precision: 0 }, grid: { color: "rgba(255,255,255,0.06)" } },
            },
        },
    });
}

function renderDoughnutChart(canvasId, labels, data, colors) {
    const existing = chartInstances[canvasId];
    if (existing) {
        existing.data.labels = labels;
        existing.data.datasets[0].data = data;
        existing.data.datasets[0].backgroundColor = colors;
        existing.update();
        return;
    }
    const ctx = document.getElementById(canvasId).getContext("2d");
    chartInstances[canvasId] = new Chart(ctx, {
        type: "doughnut",
        data: { labels, datasets: [{ data, backgroundColor: colors, borderWidth: 0 }] },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { position: "bottom", labels: { color: "#e5e9f0", padding: 14 } } },
        },
    });
}

function renderBarChart(canvasId, labels, data, colors) {
    const existing = chartInstances[canvasId];
    if (existing) {
        existing.data.labels = labels;
        existing.data.datasets[0].data = data;
        existing.data.datasets[0].backgroundColor = colors;
        existing.update();
        return;
    }
    const ctx = document.getElementById(canvasId).getContext("2d");
    chartInstances[canvasId] = new Chart(ctx, {
        type: "bar",
        data: { labels, datasets: [{ data, backgroundColor: colors, borderRadius: 6 }] },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
                x: { ticks: { color: "#94a3b8" }, grid: { display: false } },
                y: { beginAtZero: true, ticks: { color: "#94a3b8", precision: 0 }, grid: { color: "rgba(255,255,255,0.06)" } },
            },
        },
    });
}

/** Group a list of events (with .timestamp) into real time buckets - by hour if
 *  they all fall on one date, otherwise by date - no synthetic data is added. */
function buildEventActivityBuckets(events) {
    const withTimestamps = (events || []).filter(
        (event) => typeof event.timestamp === "string" && event.timestamp.length >= 13
    );
    if (withTimestamps.length === 0) {
        return { labels: [], counts: [], granularity: "none" };
    }

    const dateKey = (iso) => iso.slice(0, 10);
    const hourKey = (iso) => iso.slice(0, 13);

    const distinctDates = new Set(withTimestamps.map((event) => dateKey(event.timestamp)));
    const useHourly = distinctDates.size <= 1;
    const keyFn = useHourly ? hourKey : dateKey;

    const counts = new Map();
    withTimestamps.forEach((event) => {
        const key = keyFn(event.timestamp);
        counts.set(key, (counts.get(key) || 0) + 1);
    });

    const sortedKeys = Array.from(counts.keys()).sort();
    const labels = sortedKeys.map((key) => (useHourly ? `${key.slice(11, 13)}:00` : key));
    const data = sortedKeys.map((key) => counts.get(key));

    return { labels, counts: data, granularity: useHourly ? "hour" : "day" };
}

/* ---------- tables ---------- */

function renderTableError(tbodyId, colspan, message) {
    const tbody = document.getElementById(tbodyId);
    tbody.replaceChildren();
    const row = document.createElement("tr");
    row.appendChild(el("td", {
        text: message || GENERIC_ERROR_MESSAGE,
        className: "table-error",
        attrs: { colspan: String(colspan) },
    }));
    tbody.appendChild(row);
}

function buildEventRow(event) {
    const row = document.createElement("tr");
    row.appendChild(el("td", { text: formatTimestamp(event.timestamp) }));
    row.appendChild(el("td", { text: event.event_id }));
    row.appendChild(el("td", { text: event.provider || "—" }));

    const levelCell = el("td");
    levelCell.appendChild(el("span", {
        text: event.level || "Unknown", className: `badge ${levelBadgeClass(event.level)}`,
    }));
    row.appendChild(levelCell);

    row.appendChild(el("td", { text: event.log_name || "—" }));

    const fullMessage = event.message_preview || "";
    const messageCell = el("td", { className: "message-cell" });
    messageCell.textContent = truncateText(fullMessage, 90);
    messageCell.title = fullMessage;
    messageCell.tabIndex = 0;
    messageCell.setAttribute("role", "button");
    messageCell.setAttribute("aria-expanded", "false");
    let expanded = false;
    const toggle = () => {
        expanded = !expanded;
        messageCell.textContent = expanded ? fullMessage : truncateText(fullMessage, 90);
        messageCell.setAttribute("aria-expanded", String(expanded));
    };
    messageCell.addEventListener("click", toggle);
    messageCell.addEventListener("keydown", (evt) => {
        if (evt.key === "Enter" || evt.key === " ") {
            evt.preventDefault();
            toggle();
        }
    });
    row.appendChild(messageCell);

    return row;
}

function renderEventsTable(events) {
    const tbody = document.getElementById("events-table-body");
    tbody.replaceChildren();

    if (!events || events.length === 0) {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: "No events available yet.", className: "table-empty", attrs: { colspan: "6" } }));
        tbody.appendChild(row);
        return;
    }

    events.forEach((event) => {
        tbody.appendChild(buildEventRow(event));
    });
}

/**
 * Prepend newly-arrived events (already newest-first, as returned by
 * GET /api/events/recent?after_id=...) to the top of the existing
 * table, instead of re-rendering the whole thing - keeps the table
 * capped at MAX_EVENT_ROWS and marks new rows for a brief highlight
 * (see .row-new in style.css). Does nothing when there is nothing new,
 * which is the common case on most polling ticks.
 */
function prependNewEvents(events) {
    if (!events || events.length === 0) return;

    const tbody = document.getElementById("events-table-body");
    const firstRow = tbody.firstElementChild;
    if (firstRow && firstRow.children.length === 1) {
        // A single-cell row is the "no events yet" / loading / error
        // placeholder, not a real event row - clear it before prepending.
        tbody.replaceChildren();
    }

    events.forEach((event) => {
        const row = buildEventRow(event);
        row.classList.add("row-new");
        tbody.insertBefore(row, tbody.firstChild);
    });

    while (tbody.children.length > MAX_EVENT_ROWS) {
        tbody.removeChild(tbody.lastElementChild);
    }

    pushLiveActivity(events);
    advanceLastSeenEventId(events);
}

function advanceLastSeenEventId(events) {
    if (!events || events.length === 0) return;
    const ids = events.map((event) => event.id).filter((id) => typeof id === "number");
    if (ids.length === 0) return;
    const maxId = Math.max(...ids);
    if (lastSeenEventId === null || maxId > lastSeenEventId) {
        lastSeenEventId = maxId;
    }
}

/* ---------- live activity feed ---------- */

function pushLiveActivity(events) {
    // events arrive newest-first; unshift in that order so the feed's
    // own order stays newest-first after adding them to the front.
    events.forEach((event) => liveActivityFeed.unshift(event));
    liveActivityFeed.length = Math.min(liveActivityFeed.length, LIVE_FEED_MAX_ITEMS);
    renderLiveActivityFeed();
}

function renderLiveActivityFeed() {
    const list = document.getElementById("live-activity-feed");
    if (!list) return;
    list.replaceChildren();

    if (liveActivityFeed.length === 0) {
        list.appendChild(el("li", { text: "No new events observed yet this session.", className: "live-feed-empty" }));
        return;
    }

    liveActivityFeed.forEach((event) => {
        const item = el("li", { className: "live-feed-item row-new" });
        item.appendChild(el("span", { text: formatTimestamp(event.timestamp), className: "live-feed-time" }));
        item.appendChild(el("span", {
            text: `${event.provider || "—"} · #${event.event_id}`, className: "live-feed-source",
        }));
        item.appendChild(el("span", {
            text: event.level || "Unknown", className: `badge ${levelBadgeClass(event.level)}`,
        }));
        list.appendChild(item);
    });
}

function renderAnomaliesTable(anomalies) {
    const tbody = document.getElementById("anomalies-table-body");
    tbody.replaceChildren();

    if (!anomalies || anomalies.length === 0) {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: "No anomaly results available yet.", className: "table-empty", attrs: { colspan: "6" } }));
        tbody.appendChild(row);
        return;
    }

    anomalies.forEach((item) => {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: formatTimestamp(item.timestamp) }));
        row.appendChild(el("td", { text: `#${item.event_id} · ${item.provider || "—"}` }));

        const severityCell = el("td");
        severityCell.appendChild(el("span", {
            text: item.level || "Unknown", className: `badge ${levelBadgeClass(item.level)}`,
        }));
        row.appendChild(severityCell);

        const statusCell = el("td");
        statusCell.appendChild(el("span", {
            text: item.is_anomaly ? "Anomalous" : "Normal",
            className: `badge ${item.is_anomaly ? "badge-anomalous" : "badge-normal"}`,
        }));
        row.appendChild(statusCell);

        row.appendChild(el("td", {
            text: typeof item.anomaly_score === "number" ? item.anomaly_score.toFixed(4) : "—",
        }));
        row.appendChild(el("td", { text: item.model_version || "—" }));

        tbody.appendChild(row);
    });
}

function renderClassificationsTable(classifications) {
    const tbody = document.getElementById("classifications-table-body");
    tbody.replaceChildren();

    if (!classifications || classifications.length === 0) {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: "No classification results available yet.", className: "table-empty", attrs: { colspan: "5" } }));
        tbody.appendChild(row);
        return;
    }

    classifications.forEach((item) => {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: formatTimestamp(item.timestamp || item.predicted_at) }));
        row.appendChild(el("td", { text: `#${item.event_id} · ${item.provider || "—"}` }));

        const classCell = el("td");
        classCell.appendChild(el("span", {
            text: item.predicted_class || "Unknown", className: `badge ${classBadgeClass(item.predicted_class)}`,
        }));
        row.appendChild(classCell);

        const confidence = typeof item.prediction_confidence === "number"
            ? `${(item.prediction_confidence * 100).toFixed(1)}%`
            : "N/A";
        row.appendChild(el("td", { text: confidence }));

        row.appendChild(el("td", { text: item.model_version || "—" }));

        tbody.appendChild(row);
    });
}

/* ---------- notifications ---------- */

function notificationStatusBadgeClass(status) {
    switch (status) {
        case "sent":
            return "badge-normal";
        case "failed":
            return "badge-critical";
        case "skipped_due_to_cooldown":
        case "skipped_duplicate":
            return "badge-suspicious";
        default:
            return "badge-neutral";
    }
}

function renderNotificationStatus(status) {
    const enabledBadge = document.getElementById("notification-enabled-badge");
    enabledBadge.textContent = status.alerts_enabled ? "Enabled" : "Disabled";
    enabledBadge.className = `badge ${status.alerts_enabled ? "badge-normal" : "badge-neutral"}`;

    document.getElementById("notification-last-sent").textContent =
        formatTimestamp(status.last_alert_sent_at);

    const lastStatusEl = document.getElementById("notification-last-status");
    lastStatusEl.textContent = status.last_attempt_status || "No alerts evaluated yet";
}

function renderNotificationsTable(notifications) {
    const tbody = document.getElementById("notifications-table-body");
    tbody.replaceChildren();

    if (!notifications || notifications.length === 0) {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: "No alert history yet.", className: "table-empty", attrs: { colspan: "4" } }));
        tbody.appendChild(row);
        return;
    }

    notifications.forEach((item) => {
        const row = document.createElement("tr");
        row.appendChild(el("td", { text: formatTimestamp(item.created_at) }));
        row.appendChild(el("td", { text: item.subject || "—" }));

        const statusCell = el("td");
        statusCell.appendChild(el("span", {
            text: item.status, className: `badge ${notificationStatusBadgeClass(item.status)}`,
        }));
        row.appendChild(statusCell);

        row.appendChild(el("td", { text: formatTimestamp(item.sent_at) }));

        tbody.appendChild(row);
    });
}

/* ---------- reports ---------- */

function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
}

async function handleReportDownload(kind) {
    const statusEl = document.getElementById("reports-status");
    const csvButton = document.getElementById("download-csv-button");
    const pdfButton = document.getElementById("download-pdf-button");

    csvButton.disabled = true;
    pdfButton.disabled = true;
    statusEl.hidden = false;
    statusEl.textContent = `Generating ${kind.toUpperCase()} report...`;

    try {
        const { blob, filename } = kind === "csv"
            ? await api.downloadEventsCsv()
            : await api.downloadEventsPdf();
        triggerBlobDownload(blob, filename);
        statusEl.textContent = `${kind.toUpperCase()} report downloaded.`;
    } catch (err) {
        statusEl.textContent = err.message || GENERIC_ERROR_MESSAGE;
    } finally {
        csvButton.disabled = false;
        pdfButton.disabled = false;
    }
}

/* ---------- orchestration ---------- */

async function loadDashboard() {
    if (isRefreshing) return;
    isRefreshing = true;

    // Decided from state left by the PREVIOUS call, before this call
    // marks hasLoadedOnce true for the next one: a real baseline
    // (lastSeenEventId) must already exist for an incremental,
    // after_id-filtered fetch to make sense - otherwise this behaves
    // exactly like the original full-snapshot fetch.
    const useIncrementalEvents = hasLoadedOnce && lastSeenEventId !== null;
    hasLoadedOnce = true;

    const refreshButton = document.getElementById("refresh-button");
    refreshButton.disabled = true;
    hideGlobalError();
    setSummaryLoading(true);

    try {
        const health = await api.health();
        setStatus(health.ok);

        const [
            summaryResult, eventsResult, anomaliesResult,
            anomaliesSummaryResult, classificationsResult, classificationsSummaryResult,
            notificationsStatusResult, notificationsHistoryResult, collectorStatusResult,
        ] = await Promise.allSettled([
            api.dashboardSummary(),
            api.recentEvents(10, useIncrementalEvents ? lastSeenEventId : null),
            api.anomalies(10),
            api.anomaliesSummary(),
            api.classifications(10),
            api.classificationsSummary(),
            api.notificationsStatus(),
            api.notificationsHistory(5),
            api.collectorStatus(),
        ]);

        setSummaryLoading(false);

        if (summaryResult.status === "fulfilled") {
            renderSummaryCards(summaryResult.value);
        } else {
            SUMMARY_CARD_IDS.forEach((id) => { document.getElementById(id).textContent = "—"; });
            showGlobalError(summaryResult.reason.message);
        }

        if (eventsResult.status === "fulfilled") {
            if (useIncrementalEvents) {
                // Empty result is the normal case (nothing new since the
                // last poll) and intentionally leaves the table untouched
                // rather than re-rendering the same rows every tick.
                prependNewEvents(eventsResult.value);
            } else {
                renderEventsTable(eventsResult.value);
                advanceLastSeenEventId(eventsResult.value);
            }
        } else if (!useIncrementalEvents) {
            renderTableError("events-table-body", 6, eventsResult.reason.message);
        }
        // A failed incremental poll is treated as a temporary network
        // blip: the existing table is left as-is rather than replaced
        // with an error, since the data it already shows is still valid.

        if (collectorStatusResult.status === "fulfilled") {
            renderCollectorStatus(collectorStatusResult.value);
        } else {
            renderCollectorStatusUnavailable(collectorStatusResult.reason.message);
        }

        const eventChartStatus = document.getElementById("event-chart-status");
        try {
            const eventsForChart = await api.events(50);
            const { labels, counts, granularity } = buildEventActivityBuckets(eventsForChart);
            if (labels.length === 0) {
                eventChartStatus.hidden = false;
                eventChartStatus.textContent = "No event data available yet.";
            } else {
                eventChartStatus.hidden = true;
                renderLineChart(
                    "event-activity-chart", labels, counts,
                    granularity === "hour" ? "Events per hour" : "Events per day"
                );
            }
        } catch (err) {
            eventChartStatus.hidden = false;
            eventChartStatus.textContent = err.message || GENERIC_ERROR_MESSAGE;
        }

        if (anomaliesResult.status === "fulfilled") {
            renderAnomaliesTable(anomaliesResult.value);
        } else {
            renderTableError("anomalies-table-body", 6, anomaliesResult.reason.message);
        }

        const anomalyChartStatus = document.getElementById("anomaly-chart-status");
        if (anomaliesSummaryResult.status === "fulfilled") {
            const summary = anomaliesSummaryResult.value;
            if (!summary.total_analysed) {
                anomalyChartStatus.hidden = false;
                anomalyChartStatus.textContent = "No anomaly detection results available yet.";
            } else {
                anomalyChartStatus.hidden = true;
                renderDoughnutChart(
                    "anomaly-chart", ["Normal", "Anomalous"],
                    [summary.total_normal, summary.total_anomalies], ["#34d399", "#f87171"]
                );
            }
        } else {
            anomalyChartStatus.hidden = false;
            anomalyChartStatus.textContent = anomaliesSummaryResult.reason.message || GENERIC_ERROR_MESSAGE;
        }

        if (classificationsResult.status === "fulfilled") {
            renderClassificationsTable(classificationsResult.value);
        } else {
            renderTableError("classifications-table-body", 5, classificationsResult.reason.message);
        }

        const classificationChartStatus = document.getElementById("classification-chart-status");
        if (classificationsSummaryResult.status === "fulfilled") {
            const summary = classificationsSummaryResult.value;
            const labels = Object.keys(summary.counts_by_class || {});
            if (labels.length === 0) {
                classificationChartStatus.hidden = false;
                classificationChartStatus.textContent = "No classification results available yet.";
            } else {
                classificationChartStatus.hidden = true;
                const data = labels.map((label) => summary.counts_by_class[label]);
                const colors = labels.map((label, index) => colorForClass(label, index));
                renderBarChart("classification-chart", labels, data, colors);
            }
        } else {
            classificationChartStatus.hidden = false;
            classificationChartStatus.textContent = classificationsSummaryResult.reason.message || GENERIC_ERROR_MESSAGE;
        }

        if (notificationsStatusResult.status === "fulfilled") {
            renderNotificationStatus(notificationsStatusResult.value);
        } else {
            document.getElementById("notification-last-status").textContent =
                notificationsStatusResult.reason.message || GENERIC_ERROR_MESSAGE;
        }

        if (notificationsHistoryResult.status === "fulfilled") {
            renderNotificationsTable(notificationsHistoryResult.value);
        } else {
            renderTableError("notifications-table-body", 4, notificationsHistoryResult.reason.message);
        }

        updateLastRefreshed();
    } finally {
        refreshButton.disabled = false;
        isRefreshing = false;
    }
}

document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("refresh-button").addEventListener("click", loadDashboard);
    document.getElementById("global-retry-button").addEventListener("click", loadDashboard);
    document.getElementById("download-csv-button").addEventListener("click", () => handleReportDownload("csv"));
    document.getElementById("download-pdf-button").addEventListener("click", () => handleReportDownload("pdf"));
    loadDashboard();
    startAutoRefresh();

    // Pause polling while the tab is hidden (avoids wasted requests when
    // the dashboard isn't actually being watched), and resume - with an
    // immediate refresh to catch up - when it becomes visible again.
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
            stopAutoRefresh();
            updateLastRefreshed();
        } else {
            startAutoRefresh();
            loadDashboard();
        }
    });

    // Clean up the timer if the page is being unloaded/navigated away from.
    window.addEventListener("pagehide", stopAutoRefresh);
});
