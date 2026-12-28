import { Download } from "lucide-react";

/** Downloads an empty Excel file holding only the column names for the matching upload. */
export function TemplateButton({ mode }: { mode: "check" | "create" | "request" }) {
  return (
    <a href={`/api/v1/imports/template?mode=${mode}&format=xlsx`} download
      className="inline-flex items-center gap-2 rounded-md border border-ink-200 bg-white px-3 py-2 text-sm font-medium text-ink-900 hover:bg-ink-50">
      <Download className="h-4 w-4" /> Download Excel template
    </a>
  );
}
