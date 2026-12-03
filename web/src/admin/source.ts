/**
 * Where the review pages get their data. Signed out: the sample data (view-only demo,
 * ADR-0010). Signed in: the review API (#22). Both have the same shape, so the pages don't
 * care which one they use.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { fillTemplate } from "./liveData";
import {
  AdminApiError,
  adminFetch,
  groupFromApi,
  type ApproveOut,
  type DocumentOut,
  type RetireDocumentOut,
  type UploadOut,
  type VerifiedDetailOut,
  type VerifiedOut,
  type GroupOut,
  type QueueItemOut,
  type RecheckItemOut,
  type ReviewPage,
} from "./api";
import { useAdminSession } from "./session";
import { current, EditError, recheckReason, reviewList, useAdminStore } from "./store";
import type { QuestionGroup, ReviewList, VerifiedAnswer, VerifiedStatus, VerifiedVersion } from "./types";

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

// --- Verified answers (#23) ---------------------------------------------------------------------

export interface VerifiedRow {
  id: string;
  question: string;
  status: VerifiedStatus;
  version: number;
  review_by: string | null;
  recheck: boolean;
}

export interface VerifiedView {
  answer: VerifiedAnswer; // versions oldest first; the last one is current
  preview: { text: string; unresolved: string[] };
  recheck: string | null; // why it needs a re-check
}

export interface VerifiedSource {
  live: boolean;
  list: (status: VerifiedStatus | "all") => Promise<VerifiedRow[]>;
  detail: (id: string) => Promise<VerifiedView | null>;
  /** Saves a new version; resolves to the id to show next (a new version has a new id). */
  edit: (id: string, template: string, reviewBy: string | null) => Promise<string>;
  retire: (id: string) => Promise<void>;
  rechecked: (id: string) => Promise<void>;
}

const version = (v: VerifiedOut): VerifiedVersion => ({
  version: v.version,
  question: v.question,
  answer_template: v.answer_template,
  status: v.status,
  needs_recheck: v.needs_recheck ? (v.recheck_reason ?? "needs re-check") : null,
  created_at: v.approved_at,
  review_by: v.review_by,
});

function liveRecheck(v: VerifiedOut, unresolved: string[], today: string): string | null {
  if (v.status !== "active") return null;
  if (v.needs_recheck) return v.recheck_reason ?? "needs re-check";
  if (unresolved.length) return `missing_live_field: ${unresolved.join(", ")}`;
  if (v.review_by && v.review_by < today) return `review date ${v.review_by} passed`;
  return null;
}

export function useVerifiedSource(): VerifiedSource {
  const { token, signOut } = useAdminSession();
  const { state, edits } = useAdminStore();

  return useMemo<VerifiedSource>(() => {
    if (token) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      const today = new Date().toISOString().slice(0, 10);
      return {
        live: true,
        list: async (status) => {
          const page = await call<{ items: VerifiedOut[] }>(`/admin/verified?status=${status}`);
          return page.items.map((v) => ({
            id: v.id,
            question: v.question,
            status: v.status,
            version: v.version,
            review_by: v.review_by,
            recheck: liveRecheck(v, [], today) !== null,
          }));
        },
        detail: async (id) => {
          try {
            const d = await call<VerifiedDetailOut>(`/admin/verified/${id}/history`);
            return {
              answer: { id: d.current.id, group_id: d.current.group_id, versions: d.versions.map(version) },
              preview: d.preview,
              recheck: liveRecheck(d.current, d.preview.unresolved, today),
            };
          } catch (e) {
            if (e instanceof AdminApiError && (e.status === 404 || e.status === 422)) return null;
            throw e;
          }
        },
        edit: async (id, template, reviewBy) => {
          const d = await call<VerifiedDetailOut>(`/admin/verified/${id}`, {
            method: "PUT",
            body: JSON.stringify({ answer_template: template, review_by: reviewBy }),
          });
          return d.current.id;
        },
        retire: async (id) => {
          await call(`/admin/verified/${id}/retire`, { method: "POST" });
        },
        rechecked: async (id) => {
          await call(`/admin/verified/${id}/rechecked`, { method: "POST", body: "{}" });
        },
      };
    }

    return {
      live: false,
      list: async (status) =>
        state.verified
          .filter((a) => status === "all" || current(a).status === status)
          .map((a) => ({
            id: a.id,
            question: current(a).question,
            status: current(a).status,
            version: current(a).version,
            review_by: current(a).review_by,
            recheck: recheckReason(a, state) !== null,
          })),
      detail: async (id) => {
        const answer = state.verified.find((a) => a.id === id);
        if (!answer) return null;
        const filled = fillTemplate(current(answer).answer_template, state.datasets);
        return {
          answer,
          preview: { text: filled.text, unresolved: filled.missing },
          recheck: recheckReason(answer, state),
        };
      },
      edit: async (id, template, reviewBy) => {
        edits.editVerified(id, template, reviewBy);
        return id;
      },
      retire: async (id) => edits.retire(id),
      rechecked: async (id) => edits.rechecked(id),
    };
  }, [token, signOut, state, edits]);
}

// --- Documents (#24) ----------------------------------------------------------------------------

export interface DocumentRow {
  id: string;
  slug: string;
  title: string;
  version: number;
  status: "active" | "superseded" | "retired";
  effective_date: string;
  valid_until: string | null;
  expired: boolean;
  /** Search chunks (live) or headed sections (demo, read from the sample files). */
  parts: number;
}

export interface UploadFields {
  file: File;
  slug: string;
  title: string;
  effective_date: string;
  valid_until: string;
}

export interface Uploaded {
  outcome: UploadOut["outcome"];
  version: number;
  chunks: number;
  rechecked: number;
  title: string;
}

export interface DocumentsSource {
  live: boolean;
  list: () => Promise<DocumentRow[]>;
  /** Blank fields are left out, so Markdown front matter is used. */
  upload: (fields: UploadFields) => Promise<Uploaded>;
  /** Resolves to how many verified answers were flagged for re-check. */
  retire: (id: string) => Promise<number>;
}

const documentRow = (d: DocumentOut): DocumentRow => ({
  id: d.id,
  slug: d.slug,
  title: d.title,
  version: d.version,
  status: d.status,
  effective_date: d.effective_date,
  valid_until: d.valid_until,
  expired: d.expired,
  parts: d.chunks,
});

export function useDocumentsSource(): DocumentsSource {
  const { token, signOut } = useAdminSession();
  const { state } = useAdminStore();

  return useMemo<DocumentsSource>(() => {
    if (token) {
      const call = async <T,>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await adminFetch<T>(token, path, init);
        } catch (e) {
          if (e instanceof AdminApiError && e.status === 401) signOut();
          throw e;
        }
      };
      return {
        live: true,
        list: async () => (await call<{ items: DocumentOut[] }>("/admin/documents")).items.map(documentRow),
        upload: async ({ file, ...fields }) => {
          const form = new FormData();
          form.append("file", file);
          for (const [name, value] of Object.entries(fields)) {
            if (value.trim()) form.append(name, value.trim());
          }
          const out = await call<UploadOut>("/admin/documents", { method: "POST", body: form });
          return {
            outcome: out.outcome,
            version: out.version,
            chunks: out.chunks,
            rechecked: out.rechecked,
            title: out.document.title,
          };
        },
        retire: async (id) =>
          (await call<RetireDocumentOut>(`/admin/documents/${id}/retire`, { method: "POST" })).rechecked,
      };
    }

    const today = state.now.slice(0, 10);
    const viewOnly = () => Promise.reject(new EditError("View-only demo: sign in to change documents."));
    return {
      live: false,
      list: async () =>
        state.documents.map((d) => ({
          id: d.slug,
          slug: d.slug,
          title: d.title,
          version: d.version,
          status: "active",
          effective_date: d.effective_date,
          valid_until: d.valid_until,
          expired: d.valid_until !== null && d.valid_until < today,
          parts: d.sections,
        })),
      upload: viewOnly,
      retire: viewOnly,
    };
  }, [token, signOut, state]);
}
