import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { keys } from "@/lib/keys";
import { openDataFor, type OpenData } from "@/lib/open-data";

/** Which of these addresses belong to a site that also hands out its data. */
export function useOpenData(urls: string[], enabled = true): OpenData[] {
  const catalog = useQuery({ queryKey: keys.sources, queryFn: ({ signal }) => api.sources.list(signal), enabled: enabled && urls.length > 0, staleTime: 300_000 });
  return catalog.data ? openDataFor(urls, catalog.data.items) : [];
}
