import api from "./api";

/**
 * Wraps the resume-matching endpoint. Kept separate from `resumeService.js`
 * for the same reason `classificationService.js` is — a distinct subsystem
 * (TF-IDF + cosine similarity over every stored resume) with its own request
 * shape (a JSON body, not query params) and its own response contract.
 */

/**
 * Rank every uploaded resume against a job description.
 *
 * @param {string} jobDescription  Free-text job description (min 20 chars, backend-enforced).
 * @param {number|null} [topN]     Limit to the top N matches; omit for every scored resume.
 * @returns {Promise<{results: Array<{resume_id: string, filename: string, match_score: number}>, total_candidates_scored: number}>}
 */
export function matchResumes(jobDescription, topN = null) {
  return api
    .post("/resumes/match", { job_description: jobDescription, top_n: topN })
    .then((res) => res.data);
}
