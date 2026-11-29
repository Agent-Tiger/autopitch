"use client";

export default function Error({ reset }: { error: Error; reset: () => void }) {
  return (
    <div className="mx-auto max-w-md space-y-4 px-6 py-24 text-center">
      <h1 className="h2">Something broke</h1>
      <p className="muted">The page could not load. Try again in a moment.</p>
      <button className="btn btn-primary" onClick={reset}>Try again</button>
    </div>
  );
}
