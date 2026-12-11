import { useCallback, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { AlertCircle, X } from "lucide-react";
import InPopupOrPage from "./InPopupOrPage";
import { REQUEST_FAILED_EVENT } from "../services/api/client";

// The error for every failed save, booking or upload on any page (CEO 2026-12-10). The request layer announces it
// (services/api/client announceFailure). It shows where the person is looking: at the top of the open pop-up
// (#706), else inside the page, styled like the page's own notices (#702). It stays until dismissed or the page
// changes.
export default function PageRequestErrors() {
  const [message, setMessage] = useState(null);
  const location = useLocation();
  const dismiss = useCallback(() => setMessage(null), []);

  useEffect(() => {
    const show = (event) => setMessage(event.detail?.message || "Not saved: the request failed.");
    window.addEventListener(REQUEST_FAILED_EVENT, show);
    return () => window.removeEventListener(REQUEST_FAILED_EVENT, show);
  }, []);

  useEffect(() => { setMessage(null); }, [location.pathname]);

  return (
    <InPopupOrPage show={message}>
      {message ? (
        <div role="alert" className="mt-4 flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3
          text-sm font-medium text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
          <AlertCircle className="mt-0.5 h-4 w-4 flex-shrink-0" aria-hidden="true" />
          <p className="min-w-0 flex-1 break-words">{message}</p>
          <button type="button" onClick={dismiss} aria-label="Dismiss message"
            className="flex-shrink-0 rounded p-0.5 opacity-70 hover:bg-red-100 hover:opacity-100 dark:hover:bg-red-900/40">
            <X className="h-4 w-4" />
          </button>
        </div>
      ) : null}
    </InPopupOrPage>
  );
}
