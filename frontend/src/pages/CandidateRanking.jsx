import { useState } from "react";
import { FiAlertTriangle, FiSearch, FiTrendingUp } from "react-icons/fi";
import { Link } from "react-router-dom";

import EmptyState from "../components/EmptyState.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import PageHeader from "../components/PageHeader.jsx";
import { useToast } from "../hooks/useToast";
import { matchResumes } from "../services/matchingService";

const MIN_JOB_DESCRIPTION_LENGTH = 20;

/**
 * Ranks every uploaded resume against a pasted job description via
 * `POST /resumes/match` — real TF-IDF + cosine similarity scores from the
 * backend, never estimated or invented client-side. See
 * `resume_matching_service.py` for how the score is actually computed.
 */
export default function CandidateRanking() {
  const toast = useToast();
  const [jobDescription, setJobDescription] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);

  const trimmedLength = jobDescription.trim().length;
  const tooShort = trimmedLength > 0 && trimmedLength < MIN_JOB_DESCRIPTION_LENGTH;

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (trimmedLength < MIN_JOB_DESCRIPTION_LENGTH) return;

    setLoading(true);
    setError(null);
    try {
      const data = await matchResumes(jobDescription.trim());
      setResult(data);
      if (data.total_candidates_scored === 0) {
        toast.info("No resumes could be scored — upload a resume first.");
      } else {
        toast.success(`Ranked ${data.total_candidates_scored} resume(s).`);
      }
    } catch (err) {
      setError(err.message || "Unable to rank resumes. Please try again.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div>
      <PageHeader
        title="Candidate Ranking"
        subtitle="Rank every uploaded resume against a job description."
      />

      <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-card">
        <form onSubmit={handleSubmit}>
          <label htmlFor="job-description" className="text-sm font-medium text-slate-700">
            Job description
          </label>
          <textarea
            id="job-description"
            rows={6}
            value={jobDescription}
            onChange={(event) => setJobDescription(event.target.value)}
            placeholder="Paste a job description here — e.g. &quot;We are hiring a Backend Developer with strong Python and FastAPI experience...&quot;"
            className="mt-2 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder:text-slate-400 focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500"
          />
          <div className="mt-1 flex items-center justify-between">
            <p className="text-xs text-slate-400">
              {tooShort
                ? `At least ${MIN_JOB_DESCRIPTION_LENGTH} characters (${trimmedLength} so far).`
                : "Every uploaded resume's extracted text is scored against this — no resume needs to be parsed first."}
            </p>
          </div>
          <button
            type="submit"
            disabled={loading || trimmedLength < MIN_JOB_DESCRIPTION_LENGTH}
            className="mt-4 flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {loading ? <LoadingSpinner size="sm" /> : <FiSearch className="h-4 w-4" />}
            Rank candidates
          </button>
        </form>
      </div>

      {loading && (
        <div className="mt-6 flex justify-center py-12" aria-live="polite">
          <LoadingSpinner size="lg" />
        </div>
      )}

      {!loading && error && (
        <div className="mt-6 rounded-lg border border-amber-200 bg-amber-50 p-4">
          <div className="flex items-start gap-2">
            <FiAlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <div>
              <p className="text-sm font-medium text-amber-900">Unable to rank resumes.</p>
              <p className="mt-0.5 text-sm text-amber-700">{error}</p>
            </div>
          </div>
        </div>
      )}

      {!loading && !error && result && (
        <div className="mt-6 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-card">
          {result.results.length === 0 ? (
            <EmptyState
              icon={FiTrendingUp}
              title="No resumes to rank"
              message={
                result.total_candidates_scored === 0
                  ? "Upload a resume first, or check that its PDF has extractable text."
                  : "No results returned for this job description."
              }
              action={
                <Link
                  to="/upload"
                  className="rounded-lg bg-primary-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-primary-700"
                >
                  Upload a resume
                </Link>
              }
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[560px] divide-y divide-slate-200 text-sm">
                <thead className="bg-slate-50">
                  <tr>
                    <th className="px-4 py-3 text-left text-xs font-semibold uppercase tracking-wide text-slate-500">
                      Rank
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-semibold uppercase tracking-wide text-slate-500">
                      Candidate
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-semibold uppercase tracking-wide text-slate-500">
                      Match Score
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {result.results.map((candidate, index) => {
                    const percent = Math.max(0, Math.min(100, candidate.match_score * 100));
                    return (
                      <tr key={candidate.resume_id} className="hover:bg-slate-50">
                        <td className="px-4 py-3 font-medium text-slate-500">{index + 1}</td>
                        <td className="max-w-[260px] truncate px-4 py-3">
                          <Link
                            to={`/resumes/${candidate.resume_id}`}
                            className="font-medium text-primary-700 hover:underline"
                          >
                            {candidate.filename}
                          </Link>
                        </td>
                        <td className="px-4 py-3">
                          <div className="flex items-center gap-2">
                            <div className="h-1.5 w-24 overflow-hidden rounded-full bg-slate-100">
                              <div
                                className="h-full rounded-full bg-primary-600"
                                style={{ width: `${percent}%` }}
                              />
                            </div>
                            <span className="tabular-nums text-xs font-medium text-slate-600">
                              {percent.toFixed(1)}%
                            </span>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          <p className="border-t border-slate-100 px-4 py-3 text-xs text-slate-400">
            Scored {result.total_candidates_scored} resume(s) by TF-IDF cosine similarity to the
            job description above — a ranking signal, not a calibrated probability. Resumes whose
            PDF text couldn&apos;t be extracted are skipped, not scored as zero.
          </p>
        </div>
      )}

      {!loading && !error && !result && (
        <div className="mt-6">
          <EmptyState
            icon={FiTrendingUp}
            title="No ranking yet"
            message="Paste a job description above and click &quot;Rank candidates&quot; to see how every uploaded resume compares."
          />
        </div>
      )}
    </div>
  );
}
