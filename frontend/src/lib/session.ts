import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { keys } from "@/lib/keys";
import type { UserOut } from "@/lib/types";

export function useAuthStatus() {
  return useQuery({ queryKey: keys.auth, queryFn: ({ signal }) => api.auth.status(signal), staleTime: 5 * 60_000, retry: 2 });
}

/** The signed-in person. Only used below the sign-in gate, where there always is one. */
export function useUser(): UserOut | null {
  return useAuthStatus().data?.user ?? null;
}
