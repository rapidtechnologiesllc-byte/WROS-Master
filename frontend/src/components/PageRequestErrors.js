import { useCallback, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { ScreenLevelBanner } from "./ScreenLevelBanner";
import { REQUEST_FAILED_EVENT } from "../services/api/client";

// The page-level error for every failed save, booking or upload on any page (CEO 2026-12-10). The request layer
// announces it (services/api/client announceFailure); this shows it pinned at the top of the page until dismissed
// or the user moves to another page, so a reason is never lost below the fold.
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

  return <ScreenLevelBanner type="error" message={message} onDismiss={dismiss} autoDismissMs={0} />;
}
