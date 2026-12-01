import { UserIcon } from "@heroicons/react/20/solid";
import Card from "../ui/Card";

/** Live for an entry the signed-in FPL account doesn't own: FPL only serves a
 * manager's live team (`/my-team/`) to that manager, so it answers 403. The
 * login itself is fine, so this offers Squad (public picks, any entry) and a
 * way to sign in as someone else rather than a re-login prompt. */
export default function LiveNotOwnerNotice({
  entry,
  onShowSquad,
  onSignOut,
}: {
  entry: number | "";
  onShowSquad: () => void;
  onSignOut: () => void;
}) {
  return (
    <div className="flex items-start justify-center px-4 pt-10 lg:pt-16">
      <Card className="w-full max-w-md p-6">
        <div className="mb-4 flex items-start gap-3">
          <div className="grid h-10 w-10 shrink-0 place-content-center rounded-xl bg-primary/10 text-primary-strong">
            <UserIcon className="h-5 w-5" aria-hidden="true" />
          </div>
          <div>
            <h2 className="text-lg leading-tight font-semibold text-foreground">This isn't your team</h2>
            <p className="mt-1 text-sm leading-snug text-muted-foreground">
              You're signed in to an FPL account that doesn't own team {entry}. FPL only shows a team's live picks to
              its manager — Squad view shows anyone's, or set your own Team ID in Settings.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn btn-primary cursor-pointer" onClick={onShowSquad}>
            Show Squad view
          </button>
          <button type="button" className="btn cursor-pointer" onClick={onSignOut}>
            Sign in as someone else
          </button>
        </div>
      </Card>
    </div>
  );
}
