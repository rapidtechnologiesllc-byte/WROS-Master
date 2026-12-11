import { Component } from "react";
import { isStaleVersionError, reloadForNewVersion } from "../utils/lazyScreen";

// Contains a crash to the open screen. Without it, one screen's render error unmounts the whole app shell,
// sidebar included, and the user is left on a blank page with no way to navigate away.
// resetKey (the route path) clears the error when the user goes somewhere else.
export default class ScreenErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error("[ScreenErrorBoundary] screen failed to render", error, info?.componentStack);
  }

  componentDidUpdate(prevProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  render() {
    if (!this.state.error) return this.props.children;
    // a tab opened before a deploy: only the new version can show the screen (#711)
    const stale = isStaleVersionError(this.state.error);
    const reason = String(this.state.error?.message || "").trim();
    return (
      <div role="alert" className="rounded-2xl border border-red-200 bg-white p-6 shadow-sm dark:border-red-900 dark:bg-gray-800">
        <h2 className="text-base font-bold text-gray-900 dark:text-gray-100">
          {stale ? "A newer version of WROS is out" : "This screen could not be shown"}
        </h2>
        <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
          {stale
            ? "This tab is still running the earlier version. Reload to open this screen; nothing you saved is lost."
            : "The menu still works. Try again, or pick another screen from the menu."}
        </p>
        {!stale && reason ? (
          <p className="mt-2 text-xs text-gray-500 dark:text-gray-400">What failed: {reason}</p>
        ) : null}
        <button
          type="button"
          onClick={() => (stale ? reloadForNewVersion() : this.setState({ error: null }))}
          className="mt-4 rounded-lg bg-bx-orange px-3 py-2 text-sm font-semibold text-white hover:bg-bx-orange-hover focus:outline-none focus:ring-2 focus:ring-bx-orange focus:ring-offset-2"
        >
          {stale ? "Reload" : "Try again"}
        </button>
      </div>
    );
  }
}
