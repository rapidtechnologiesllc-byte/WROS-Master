import { Component } from "react";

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
    return (
      <div role="alert" className="rounded-2xl border border-red-200 bg-white p-6 shadow-sm dark:border-red-900 dark:bg-gray-800">
        <h2 className="text-base font-bold text-gray-900 dark:text-gray-100">This screen could not be shown</h2>
        <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
          The menu still works. Try again, or pick another screen from the menu.
        </p>
        <button
          type="button"
          onClick={() => this.setState({ error: null })}
          className="mt-4 rounded-lg bg-bx-orange px-3 py-2 text-sm font-semibold text-white hover:bg-bx-orange-hover focus:outline-none focus:ring-2 focus:ring-bx-orange focus:ring-offset-2"
        >
          Try again
        </button>
      </div>
    );
  }
}
