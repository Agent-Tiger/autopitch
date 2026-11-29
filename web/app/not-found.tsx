import Link from "next/link";

export default function NotFound() {
  return (
    <div className="mx-auto max-w-md space-y-4 px-6 py-24 text-center">
      <h1 className="h2">Page not found</h1>
      <p className="muted">It may be private, or it may have moved.</p>
      <Link className="btn btn-primary" href="/ideas">read the pitches</Link>
    </div>
  );
}
