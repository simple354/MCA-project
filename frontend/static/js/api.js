/*
Centralized API layer for the dashboard (Phase 6).

Every dashboard component reads through the functions here instead of
calling fetch() directly, so error handling (network failures, invalid
JSON, HTTP/API-level errors) is handled once, consistently, and the
error message shown to the user never includes anything the backend did
not intend to expose (see backend/api/responses.py - error responses are
always {"success": false, "error": {"code", "message"}}, never a stack
trace or connection string).
*/

class ApiError extends Error {
    constructor(message) {
        super(message);
        this.name = "ApiError";
    }
}

const GENERIC_ERROR_MESSAGE = "Unable to connect to the monitoring service.";

/**
 * Call a backend endpoint that follows the Phase 5 response envelope
 * ({"success": true, "data": ...} or {"success": false, "error": {...}}).
 * Returns the parsed "data" value, or throws ApiError with a safe,
 * user-facing message on any failure.
 */
async function apiGet(path) {
    let response;
    try {
        response = await fetch(path, { headers: { Accept: "application/json" }, cache: "no-store" });
    } catch (networkError) {
        throw new ApiError(GENERIC_ERROR_MESSAGE);
    }

    let body;
    try {
        body = await response.json();
    } catch (parseError) {
        throw new ApiError(GENERIC_ERROR_MESSAGE);
    }

    if (!body || typeof body !== "object") {
        throw new ApiError(GENERIC_ERROR_MESSAGE);
    }

    if (!response.ok || body.success === false) {
        const message = body.error && body.error.message ? body.error.message : GENERIC_ERROR_MESSAGE;
        throw new ApiError(message);
    }

    return body.data;
}

const api = {
    /** GET /api/health - does not use the standard envelope. */
    async health() {
        try {
            const response = await fetch("/api/health", { headers: { Accept: "application/json" }, cache: "no-store" });
            if (!response.ok) {
                return { ok: false };
            }
            const body = await response.json();
            return { ok: body && body.status === "ok" };
        } catch (err) {
            return { ok: false };
        }
    },

    dashboardSummary: () => apiGet("/api/dashboard/summary"),
    collectorStatus: () => apiGet("/api/collector/status"),

    /**
     * Download a report file (CSV/PDF). Unlike apiGet(), a success
     * response here is a raw file, not the {success,data} envelope - a
     * failure response still uses that envelope, so its message is safe
     * to show directly to the user.
     */
    async downloadReport(path, filenameFallback) {
        let response;
        try {
            response = await fetch(path, { headers: { Accept: "application/octet-stream, application/json" } });
        } catch (networkError) {
            throw new ApiError(GENERIC_ERROR_MESSAGE);
        }

        if (!response.ok) {
            let message = GENERIC_ERROR_MESSAGE;
            try {
                const body = await response.json();
                if (body && body.error && body.error.message) message = body.error.message;
            } catch (parseError) {
                // Keep the generic message if the error body wasn't valid JSON.
            }
            throw new ApiError(message);
        }

        const blob = await response.blob();
        const disposition = response.headers.get("Content-Disposition") || "";
        const match = disposition.match(/filename="?([^";]+)"?/);
        const filename = match ? match[1] : filenameFallback;
        return { blob, filename };
    },
    downloadEventsCsv: () => api.downloadReport("/api/reports/events/csv", "event_report.csv"),
    downloadEventsPdf: () => api.downloadReport("/api/reports/events/pdf", "event_report.pdf"),
    recentEvents: (limit = 10, afterId = null) => {
        const afterParam = afterId !== null && afterId !== undefined
            ? `&after_id=${encodeURIComponent(afterId)}` : "";
        return apiGet(`/api/events/recent?limit=${encodeURIComponent(limit)}${afterParam}`);
    },
    events: (limit = 50) => apiGet(`/api/events?limit=${encodeURIComponent(limit)}`),
    anomalies: (limit = 10) => apiGet(`/api/anomalies?limit=${encodeURIComponent(limit)}`),
    anomaliesSummary: () => apiGet("/api/anomalies/summary"),
    classifications: (limit = 10) => apiGet(`/api/classifications?limit=${encodeURIComponent(limit)}`),
    classificationsSummary: () => apiGet("/api/classifications/summary"),
    notificationsStatus: () => apiGet("/api/notifications/status"),
    notificationsHistory: (limit = 5) => apiGet(`/api/notifications/history?limit=${encodeURIComponent(limit)}`),
};
