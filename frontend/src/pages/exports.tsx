import { Link } from "react-router";
import { EmptyState, PageHeader } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { ExportTable } from "@/features/exports/export-table";

export default function ExportsPage() {
  return (
    <>
      <PageHeader title="Exports" note="Every file made from your results. Make a new one from a job's results." />
      <ExportTable
        empty={
          <EmptyState
            title="No exports yet"
            action={
              <Button asChild>
                <Link to="/results">Go to results</Link>
              </Button>
            }
          >
            Open a job&apos;s results, narrow them down if you like, and choose Export.
          </EmptyState>
        }
      />
    </>
  );
}
