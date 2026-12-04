/** Renders blocks from the sample documents (paragraphs, lists, tables, **bold**). */
import type { ReactNode } from "react";
import { inline, type Block } from "../content/markdown";

const PRICE_PHRASE = /see current prices/i;

interface Props {
  blocks: Block[];
  /** When given, "see current prices" becomes a button that asks the chat. */
  onAskPrice?: () => void;
}

function Inline({ text, onAskPrice }: { text: string; onAskPrice?: () => void }) {
  const out: ReactNode[] = [];
  inline(text).forEach((part, i) => {
    const pieces = onAskPrice ? part.text.split(PRICE_PHRASE) : [part.text];
    pieces.forEach((piece, j) => {
      if (j > 0) {
        out.push(
          <button key={`${i}-${j}-ask`} type="button" className="link-button" onClick={onAskPrice}>
            ask our assistant for the current price
          </button>,
        );
      }
      if (piece) out.push(part.bold ? <strong key={`${i}-${j}`}>{piece}</strong> : piece);
    });
  });
  return <>{out}</>;
}

export function Prose({ blocks, onAskPrice }: Props) {
  return (
    <>
      {blocks.map((block, i) => {
        switch (block.type) {
          case "heading": {
            const Tag = block.level <= 3 ? "h3" : "h4";
            return <Tag key={i}>{block.text}</Tag>;
          }
          case "paragraph":
            return (
              <p key={i}>
                <Inline text={block.text} onAskPrice={onAskPrice} />
              </p>
            );
          case "list": {
            const Tag = block.ordered ? "ol" : "ul";
            return (
              <Tag key={i}>
                {block.items.map((item, j) => (
                  <li key={j}>
                    <Inline text={item} onAskPrice={onAskPrice} />
                  </li>
                ))}
              </Tag>
            );
          }
          case "table":
            return (
              <div key={i} className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      {block.header.map((h, j) => (
                        <th key={j} scope="col">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, j) => (
                      <tr key={j}>
                        {row.map((cell, k) => (
                          <td key={k}>
                            <Inline text={cell} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
        }
      })}
    </>
  );
}
