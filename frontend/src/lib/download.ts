import { api } from "@/lib/api";

export function startDownload(exportId: string) {
  const link = document.createElement("a");
  link.href = api.exports.downloadUrl(exportId);
  link.download = "";
  document.body.append(link);
  link.click();
  link.remove();
}
