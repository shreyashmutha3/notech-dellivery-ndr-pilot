import React from "react";

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, errorMessage: "" };
  }

  static getDerivedStateFromError(error) {
    return {
      hasError: true,
      errorMessage: error?.message ? String(error.message) : "Unexpected rendering error",
    };
  }

  componentDidCatch(error) {
    // Log error name/message only (never secrets or PII)
    if (typeof console !== "undefined" && console.error) {
      console.error(`[ErrorBoundary:${this.props.name || "app"}]`, error?.message || error);
    }
  }

  handleReset = () => {
    this.setState({ hasError: false, errorMessage: "" });
  };

  render() {
    if (this.state.hasError) {
      const dark = Boolean(this.props.darkMode);
      return (
        <div
          role="alert"
          className={`rounded-2xl border p-6 text-sm ${
            dark
              ? "border-rose-800 bg-rose-950/60 text-rose-100"
              : "border-rose-200 bg-rose-50 text-rose-900"
          }`}
        >
          <h2 className="font-bold text-base">
            Something went wrong in {this.props.name || "this view"}
          </h2>
          <p className="mt-1.5 text-xs opacity-90">
            {this.state.errorMessage || "An unexpected UI error occurred."}
          </p>
          <button
            type="button"
            onClick={this.handleReset}
            className="mt-4 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700"
          >
            Try Again
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
