import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect } from "react";
import { BrowserRouter, Route, Routes, useLocation } from "react-router";
import { EmptyState, ErrorNote, LoadingRows, PageHeader } from "@/components/bits";
import { ErrorBoundary } from "@/components/error-boundary";
import { Shell } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ExportNotices } from "@/features/exports/export-notices";
import { setUnauthorizedHandler } from "@/lib/api";
import { keys } from "@/lib/keys";
import { LiveProvider } from "@/lib/live/LiveProvider";
import { useAuthStatus } from "@/lib/session";
import type { AuthStatus } from "@/lib/types";
import { AuthPage } from "@/pages/auth";
import { Link } from "react-router";

const OverviewPage = lazy(() => import("@/pages/overview"));
const NewCrawlPage = lazy(() => import("@/pages/new-crawl"));
const JobsPage = lazy(() => import("@/pages/jobs"));
const JobPage = lazy(() => import("@/pages/job"));
const BotsPage = lazy(() => import("@/pages/bots"));
const LogsPage = lazy(() => import("@/pages/logs"));
const ResultsPage = lazy(() => import("@/pages/results"));
const ExportsPage = lazy(() => import("@/pages/exports"));
const SchemasPage = lazy(() => import("@/pages/schemas"));
const SourcesPage = lazy(() => import("@/pages/sources"));
const SettingsPage = lazy(() => import("@/pages/settings"));

function Screens() {
  const { pathname } = useLocation();
  return (
    <ErrorBoundary resetKey={pathname}>
      <Suspense fallback={<LoadingRows />}>
        <Routes>
          <Route index element={<OverviewPage />} />
          <Route path="new" element={<NewCrawlPage />} />
          <Route path="jobs" element={<JobsPage />} />
          <Route path="jobs/:jobId/:tab?" element={<JobPage />} />
          <Route path="bots" element={<BotsPage />} />
          <Route path="logs" element={<LogsPage />} />
          <Route path="results" element={<ResultsPage />} />
          <Route path="exports" element={<ExportsPage />} />
          <Route path="schemas" element={<SchemasPage />} />
          <Route path="sources" element={<SourcesPage />} />
          <Route path="settings/:section?" element={<SettingsPage />} />
          <Route
            path="*"
            element={
              <>
                <PageHeader title="Page not found" />
                <EmptyState
                  title="There is nothing at this address"
                  action={
                    <Button asChild>
                      <Link to="/">Go to the overview</Link>
                    </Button>
                  }
                />
              </>
            }
          />
        </Routes>
      </Suspense>
    </ErrorBoundary>
  );
}

function Gate() {
  const client = useQueryClient();
  const status = useAuthStatus();

  useEffect(() => {
    // Any request that finds the session gone brings back the sign-in form, at the same address.
    setUnauthorizedHandler(() => {
      client.setQueryData<AuthStatus>(keys.auth, (old) => (old ? { ...old, user: null } : old));
      void client.invalidateQueries({ queryKey: keys.auth });
    });
    return () => setUnauthorizedHandler(null);
  }, [client]);

  if (status.isPending) {
    return (
      <main className="p-8">
        <LoadingRows rows={3} />
      </main>
    );
  }
  if (!status.data) {
    return (
      <main className="mx-auto max-w-xl p-8">
        <ErrorNote error={status.error} onRetry={() => void status.refetch()} />
      </main>
    );
  }
  if (!status.data.user) return <AuthPage key={String(status.data.setup_required)} status={status.data} />;
  return (
    <LiveProvider>
      <ExportNotices />
      <Shell>
        <Screens />
      </Shell>
    </LiveProvider>
  );
}

export function App() {
  return (
    <TooltipProvider delayDuration={350}>
      <BrowserRouter>
        <Gate />
      </BrowserRouter>
      <Toaster />
    </TooltipProvider>
  );
}
