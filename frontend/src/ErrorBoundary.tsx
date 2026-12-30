// If drawing the screen fails, show what broke instead of a white screen.
// React wipes the whole screen on a render error: without this boundary the user sees only a blank screen.
import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";

type State = { error: Error | null; where: string };

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null, where: "" };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[ErrorBoundary]", error, info.componentStack);
    this.setState({ where: info.componentStack ?? "" });
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div style={{ padding: 24, fontFamily: "system-ui, sans-serif" }}>
        <h2>Something broke while drawing the page.</h2>
        <pre style={{ whiteSpace: "pre-wrap", color: "#cf222e" }}>{String(this.state.error.stack ?? this.state.error)}</pre>
        <details><summary>Where</summary><pre style={{ whiteSpace: "pre-wrap" }}>{this.state.where}</pre></details>
        <button type="button" onClick={() => window.location.reload()}>Reload</button>
      </div>
    );
  }
}