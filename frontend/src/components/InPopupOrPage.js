import { useLayoutEffect, useState } from "react";
import { createPortal } from "react-dom";

// The open pop-up, if any: the last dialog or full-screen overlay on the page that is shown. Its panel (an overlay's
// first child) is where a message goes, so it is seen where the person is working.
export function openPopup(root = document) {
  const shown = (el) => el.style.display !== "none" && !el.closest("[hidden]");
  const overlays = [...root.querySelectorAll('[role="dialog"], .fixed.inset-0')].filter(shown);
  const top = overlays[overlays.length - 1];
  if (!top) return null;
  return top.getAttribute("role") === "dialog" ? top : top.firstElementChild || top;
}

// #706 (CEO 2026-12-10): "the error message is showing on the main screen but not on the pop up". A message rendered
// through this shows at the top of the open pop-up when there is one, and in place on the page otherwise. Use it for
// every page-level notice (validation, failed saves) that can be raised while a pop-up is open. `show` is the
// message itself: the place is chosen again only when it changes.
export default function InPopupOrPage({ show, children }) {
  const [slot, setSlot] = useState(null);

  useLayoutEffect(() => {
    if (!show) return undefined;
    const popup = openPopup();
    if (!popup) {
      setSlot(null);
      return undefined;
    }
    const node = document.createElement("div");
    node.dataset.inPopupSlot = "";
    node.className = "px-6 pt-4";
    popup.insertBefore(node, popup.firstChild);
    setSlot(node);
    return () => node.remove();
  }, [show]);

  if (!show) return null;
  return slot ? createPortal(children, slot) : children;
}
