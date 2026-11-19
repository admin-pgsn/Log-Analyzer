import { Component, type ReactNode } from "react";

/** Shows a generic message on any render error. Error details are never displayed (they may
 * contain identifiers) and nothing is sent anywhere. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  render() {
    if (this.state.failed) {
      return (
        <div role="alert" className="error-panel">
          Something went wrong while displaying this page. Reload the page; if the problem
          remains, report it to the D3 team.
        </div>
      );
    }
    return this.props.children;
  }
}
