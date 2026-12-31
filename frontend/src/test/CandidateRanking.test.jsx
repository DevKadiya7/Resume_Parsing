import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../services/matchingService", () => ({
  matchResumes: vi.fn(),
}));

const { matchResumes } = await import("../services/matchingService");
const CandidateRanking = (await import("../pages/CandidateRanking.jsx")).default;
const { MATCH_RESULT, renderWithProviders } = await import("./utils.jsx");

const LONG_ENOUGH_JOB_DESCRIPTION =
  "We are hiring a Backend Developer with strong Python and FastAPI experience.";

async function fillAndSubmit(text = LONG_ENOUGH_JOB_DESCRIPTION) {
  await userEvent.type(screen.getByLabelText(/job description/i), text);
  await userEvent.click(screen.getByRole("button", { name: /rank candidates/i }));
}

describe("CandidateRanking", () => {
  beforeEach(() => {
    matchResumes.mockResolvedValue(MATCH_RESULT);
  });

  it("does not call the API until the form is submitted", () => {
    renderWithProviders(<CandidateRanking />);
    expect(matchResumes).not.toHaveBeenCalled();
  });

  it("disables submit until the job description meets the minimum length", async () => {
    renderWithProviders(<CandidateRanking />);
    const submitButton = screen.getByRole("button", { name: /rank candidates/i });
    expect(submitButton).toBeDisabled();

    await userEvent.type(screen.getByLabelText(/job description/i), "too short");
    expect(submitButton).toBeDisabled();

    await userEvent.type(screen.getByLabelText(/job description/i), " but now long enough");
    expect(submitButton).not.toBeDisabled();
  });

  it("submits the job description and renders real ranked results", async () => {
    renderWithProviders(<CandidateRanking />);

    await fillAndSubmit();

    await waitFor(() => expect(matchResumes).toHaveBeenCalledWith(LONG_ENOUGH_JOB_DESCRIPTION));
    expect(await screen.findByText("jane_doe_resume.pdf")).toBeInTheDocument();
    expect(screen.getByText("john_smith_resume.pdf")).toBeInTheDocument();
    // 0.4123 -> 41.2%, 0.2871 -> 28.7%
    expect(screen.getByText("41.2%")).toBeInTheDocument();
    expect(screen.getByText("28.7%")).toBeInTheDocument();
  });

  it("renders results already sorted by score, most relevant first", async () => {
    renderWithProviders(<CandidateRanking />);
    await fillAndSubmit();

    await screen.findByText("jane_doe_resume.pdf");
    const rows = screen.getAllByRole("row").slice(1); // drop the header row
    expect(rows[0]).toHaveTextContent("jane_doe_resume.pdf");
    expect(rows[1]).toHaveTextContent("john_smith_resume.pdf");
  });

  it("links each candidate to their resume details page", async () => {
    renderWithProviders(<CandidateRanking />);
    await fillAndSubmit();

    const link = await screen.findByRole("link", { name: "jane_doe_resume.pdf" });
    expect(link).toHaveAttribute("href", "/resumes/3fa85f64-5717-4562-b3fc-2c963f66afa6");
  });

  it("shows an empty state when no resumes could be scored", async () => {
    matchResumes.mockResolvedValue({ results: [], total_candidates_scored: 0 });
    renderWithProviders(<CandidateRanking />);

    await fillAndSubmit();

    expect(await screen.findByText(/no resumes to rank/i)).toBeInTheDocument();
    // Appears both in the empty-state message and the confirming toast.
    expect(screen.getAllByText(/upload a resume first/i).length).toBeGreaterThan(0);
  });

  it("shows a friendly error message on API failure, never a fake ranking", async () => {
    matchResumes.mockRejectedValue({ message: "Could not reach the server." });
    renderWithProviders(<CandidateRanking />);

    await fillAndSubmit();

    expect(await screen.findByText(/unable to rank resumes/i)).toBeInTheDocument();
    expect(screen.getByText(/could not reach the server/i)).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows a loading state while the request is in flight", async () => {
    let resolveRequest;
    matchResumes.mockReturnValue(
      new Promise((resolve) => {
        resolveRequest = resolve;
      }),
    );
    renderWithProviders(<CandidateRanking />);

    await fillAndSubmit();
    // The submit button's own small spinner and the full-page loading
    // spinner both render simultaneously while the request is in flight.
    expect(screen.getAllByRole("status", { name: /loading/i }).length).toBeGreaterThan(0);

    resolveRequest(MATCH_RESULT);
    await screen.findByText("jane_doe_resume.pdf");
  });
});
