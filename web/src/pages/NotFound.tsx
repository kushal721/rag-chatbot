import { business } from "../content/business";
import { Link } from "../router";
import { usePageTitle } from "./usePageTitle";

export function NotFound() {
  usePageTitle(`Page not found — ${business.name}`);
  return (
    <div className="container prose prose--narrow not-found">
      <h1>We couldn't find that page</h1>
      <p>
        The trail may have moved. Head back to <Link to="/">the home page</Link> or browse{" "}
        <Link to="/#treks">our treks</Link>.
      </p>
    </div>
  );
}
