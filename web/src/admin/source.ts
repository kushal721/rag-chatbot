/**
 * Where the review pages get their data. Signed out: the sample data (view-only demo,
 * ADR-0010). Signed in: the review API (#22). Both have the same shape, so the pages don't
 * care which one they use.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AdminApiError,
  adminFetch,
  groupFromApi,
  type ApproveOut,
  type GroupOut,
  type QueueItemOut,
  type RecheckItemOut,
  type ReviewPage,
} from "./api";
import { useAdminSession } from "./session";
import { current, recheckReason, reviewList, useAdminStore } from "./store";
import type { QuestionGroup, ReviewList } from "./types";

export interface QueueRow {
  id: string;
  canonical_question: string;
  topic: string | null;
  ask_count: number;
  last_asked: string;
  latest_confidence: number | null;
  fallback_reason: string | null;
  flags: string[];
}

export interface RecheckRow {
  verified_answer_id: string;
  question: string;
  version: number;
  reason: string;
}

export interface ListPage {
  groups: QueueRow[];
  recheck: RecheckRow[];
  total: number;
  pageSize: number;
}

export interface Approved {
  template: string;
  converted: { literal: string; placeholder: string }[];
}

export interface ReviewSource {
  live: boolean;
  list: (list: ReviewList, page: number) => Promise<ListPage>;
  counts: () => Promise<Record<ReviewList, number>>;
  group: (id: string) => Promise<QuestionGroup | null>;
  /** `template` null = approve the draft as it is (live values converted by the API). */
  approve: (id: string, template: string | null, reviewBy: string | null) => Promise<Approved>;
  outOfScope: (id: string, note: string | null) => Promise<void>;
  docsMissing: (id: string, note: string) => Promise<void>;
}

const LISTS: ReviewList[] = ["unanswered", "thumbs_down", "recheck"];
const DEMO_PAGE = 1000;

export function useReviewSource(): ReviewSource {
  const { token, signOut } = useAdminSession();
  const { state, edits } = useAdminStore();

  const call = useCallback(
    async <T,>(path: string, init?: RequestInit): Promise<T> => {
      try {
        return await adminFetch<T>(token!, path, init);
      } catch (e) {
        if (e instanceof AdminApiError && e.status === 401) signOut();
        throw e;
      }
    },
    [token, signOut],
  );

  return useMemo<ReviewSource>(() => {
    if (token) {
      const page = (list: ReviewList, n: number) =>
        call<ReviewPage<QueueItemOut | RecheckItemOut>>(`/admin/review?list=${list}&page=${n}`);
      return {
        live: true,
        list: async (list, n) => {
          const p = await page(list, n);
          return list === "recheck"
            ? { groups: [], recheck: p.items as RecheckItemOut[], total: p.total, pageSize: p.page_size }
            : { groups: p.items as QueueItemOut[], recheck: [], total: p.total, pageSize: p.page_size };
        },
        counts: async () => {
          const pages = await Promise.all(LISTS.map((l) => page(l, 1)));
          return Object.fromEntries(LISTS.map((l, i) => [l, pages[i]!.total])) as Record<ReviewList, number>;
        },
        group: async (id) => {
          try {
            return groupFromApi(await call<GroupOut>(`/admin/groups/${id}`));
          } catch (e) {
            if (e instanceof AdminApiError && (e.status === 404 || e.status === 422)) return null;
            throw e;
          }
        },
        approve: async (id, template, reviewBy) => {
          const body = { ...(template === null ? {} : { answer_template: template }), review_by: reviewBy };
          const out = await call<ApproveOut>(`/admin/groups/${id}/approve`, {
            method: "POST",
            body: JSON.stringify(body),
          });
          return { template: out.answer_template, converted: out.converted };
        },
        outOfScope: async (id, note) => {
          await call(`/admin/groups/${id}/out-of-scope`, { method: "POST", body: JSON.stringify({ note }) });
        },
        docsMissing: async (id, note) => {
          await call(`/admin/groups/${id}/docs-missing`, { method: "POST", body: JSON.stringify({ note }) });
        },
      };
    }

    const recheck = (): RecheckRow[] =>
      state.verified
        .filter((a) => recheckReason(a, state) !== null)
        .map((a) => ({
          verified_answer_id: a.id,
          question: current(a).question,
          version: current(a).version,
          reason: recheckReason(a, state)!,
        }));
    return {
      live: false,
      list: async (list) => {
        if (list === "recheck") {
          const rows = recheck();
          return { groups: [], recheck: rows, total: rows.length, pageSize: DEMO_PAGE };
        }
        const groups = reviewList(state, list);
        return { groups, recheck: [], total: groups.length, pageSize: DEMO_PAGE };
      },
      counts: async () => ({
        unanswered: reviewList(state, "unanswered").length,
        thumbs_down: reviewList(state, "thumbs_down").length,
        recheck: recheck().length,
      }),
      group: async (id) => state.groups.find((g) => g.id === id) ?? null,
      approve: async (id, template, reviewBy) => {
        const group = state.groups.find((g) => g.id === id);
        const text = template ?? (group?.latest_answer ?? "").replace(/\s*\[[DVL]\d+\]/g, "");
        edits.approve(id, text, reviewBy);
        return { template: text, converted: [] };
      },
      outOfScope: async (id, note) => edits.outOfScope(id, note),
      docsMissing: async (id, note) => edits.docsMissing(id, note),
    };
  }, [token, call, state, edits]);
}

/** Loads `load()` and again whenever `deps` change or `reload()` is called. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [result, setResult] = useState<{ data: T | null; error: string | null; loading: boolean }>({
    data: null,
    error: null,
    loading: true,
  });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setResult((r) => ({ ...r, loading: true, error: null }));
    load().then(
      (data) => !cancelled && setResult({ data, error: null, loading: false }),
      (e: unknown) =>
        !cancelled &&
        setResult({ data: null, error: e instanceof Error ? e.message : "Something went wrong.", loading: false }),
    );
    return () => {
      cancelled = true;
    };
  }, [...deps, tick]);
  return { ...result, reload: () => setTick((t) => t + 1) };
}
