import { Component, type ReactNode } from "react";
import { EmptyState } from "@/components/bits";
import { Button } from "@/components/ui/button";

interface Props {
  children: ReactNode;
  resetKey: string;
}

/** Keeps a fault on one screen from taking down the rest. Moving to another screen clears it. */
export class ErrorBoundary extends Component<Props, { error: Error | null }> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidUpdate(previous: Props) {
    if (this.state.error && previous.resetKey !== this.props.resetKey) this.setState({ error: null });
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <EmptyState title="This screen stopped working" action={<Button onClick={() => window.location.reload()}>Reload the page</Button>}>
        Your jobs are not affected. The error was: {this.state.error.message}
      </EmptyState>
    );
  }
}
