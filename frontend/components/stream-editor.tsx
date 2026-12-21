export function MessageList({ errors, warnings }: { errors: string[]; warnings: string[] }) {
  if (errors.length === 0 && warnings.length === 0) return null;
  return (
    <ul className="message-list">
      {errors.map((message) => (
        <li key={`e-${message}`} className="message-error">
          <span aria-hidden="true">●</span> {message}
        </li>
      ))}
      {warnings.map((message) => (
        <li key={`w-${message}`} className="message-warning">
          <span aria-hidden="true">●</span> {message}
        </li>
      ))}
    </ul>
  );
}
