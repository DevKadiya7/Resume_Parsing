import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../services/api", () => ({
  default: { post: vi.fn() },
}));

const api = (await import("../services/api")).default;
const { matchResumes } = await import("../services/matchingService");

describe("matchResumes", () => {
  beforeEach(() => {
    api.post.mockResolvedValue({ data: { results: [], total_candidates_scored: 0 } });
  });

  it("posts the job description to the match endpoint", async () => {
    await matchResumes("We need a backend developer with Python experience.");

    expect(api.post).toHaveBeenCalledWith("/resumes/match", {
      job_description: "We need a backend developer with Python experience.",
      top_n: null,
    });
  });

  it("passes top_n through when provided", async () => {
    await matchResumes("A sufficiently long job description here.", 5);

    expect(api.post).toHaveBeenCalledWith("/resumes/match", {
      job_description: "A sufficiently long job description here.",
      top_n: 5,
    });
  });

  it("unwraps the response body", async () => {
    api.post.mockResolvedValue({
      data: { results: [{ resume_id: "abc", filename: "r.pdf", match_score: 0.5 }] },
    });

    const result = await matchResumes("A sufficiently long job description here.");

    expect(result.results[0].match_score).toBe(0.5);
  });

  it("propagates errors so callers can surface them", async () => {
    api.post.mockRejectedValue({ status: 422, message: "job_description too short" });

    await expect(matchResumes("short")).rejects.toMatchObject({ status: 422 });
  });
});
