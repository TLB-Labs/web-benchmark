<?php

namespace App\Support;

/** Reads form-data framing without letting PHP collapse fields or rewrite filenames. */
final class MultipartReader
{
    private const CHUNK_SIZE = 8192;
    private const MAX_ENVELOPE = 10_065_536;
    private const MAX_FRAMING_LINE = 65536;
    private string $buffer = '';
    private int $bytesRead = 0;

    public function __construct(private $source, private readonly string $boundary)
    {
    }

    public function start(): bool
    {
        $delimiter = '--'.$this->boundary;
        // MIME permits a preamble before the opening delimiter.
        do {
            $line = rtrim($this->line(), " \t");
        } while ($line !== $delimiter && $line !== $delimiter.'--');

        return $line === $delimiter;
    }

    public function headers(): array
    {
        $headers = [];
        while (($line = $this->line()) !== '') {
            if (! preg_match('/\A([a-zA-Z0-9-]+):[ \t]*(.*)\z/D', $line, $parts)) {
                throw new Problem('malformed_request');
            }

            $name = strtolower($parts[1]);
            if (isset($headers[$name])) {
                throw new Problem('malformed_request');
            }
            $headers[$name] = rtrim($parts[2], " \t");
        }

        return $headers;
    }

    public function part(callable $write): bool
    {
        $marker = "\r\n--".$this->boundary;
        $markerLength = strlen($marker);
        while (true) {
            $position = strpos($this->buffer, $marker);
            if ($position === false) {
                // Keep enough bytes to recognise a delimiter spanning two chunks.
                $this->emit(max(0, strlen($this->buffer) - $markerLength + 1), $write);
                if (! $this->readChunk()) {
                    throw new Problem('malformed_request');
                }
                continue;
            }

            $this->emit($position, $write);
            $end = $markerLength;
            // Read the suffix before deciding whether this is a delimiter or file data.
            while (strlen($this->buffer) < $end + 2 && $this->readChunk()) {
            }
            $last = substr($this->buffer, $end, 2) === '--';
            $end += $last ? 2 : 0;
            while (true) {
                $end += strspn($this->buffer, " \t", $end);
                if ($end > self::MAX_FRAMING_LINE) {
                    $this->emit($markerLength, $write);
                    continue 2;
                }
                if (strlen($this->buffer) >= $end + 2 || ! $this->readChunk()) {
                    break;
                }
            }
            if (substr($this->buffer, $end, 2) === "\r\n" || ($last && strlen($this->buffer) === $end)) {
                $this->buffer = substr($this->buffer, $end + 2);

                return ! $last;
            }

            $this->emit($markerLength, $write);
        }
    }

    public static function parameters(string $header): array
    {
        $parameters = [];
        while ($header !== '') {
            if (! preg_match('~\A[ \t]*;[ \t]*([a-z0-9!#$%&\x27*+.^_|\x60\x7E-]+)[ \t]*=[ \t]*'
                .'(?:"((?:[^"\\\\\r\n]|\\\\[^\r\n])*)"|([a-z0-9!#$%&\x27*+.^_|\x60\x7E-]+))[ \t]*~i',
                $header, $match, PREG_UNMATCHED_AS_NULL)) {
                throw new Problem('malformed_request');
            }
            $key = strtolower($match[1]);
            if (isset($parameters[$key])) {
                throw new Problem('malformed_request');
            }
            // Preserve path separators in supplied names even when the sender used
            // a literal backslash in the quoted filename instead of escaping it.
            $parameters[$key] = $match[3] ?? str_replace(['\\"', '\\\\'], ['"', '\\'], $match[2]);
            $header = substr($header, strlen($match[0]));
        }

        return $parameters;
    }

    private function line(): string
    {
        while (($end = strpos($this->buffer, "\r\n")) === false) {
            if (strlen($this->buffer) > self::MAX_FRAMING_LINE || ! $this->readChunk()) {
                throw new Problem('malformed_request');
            }
        }
        if ($end > self::MAX_FRAMING_LINE) {
            throw new Problem('malformed_request');
        }
        $line = substr($this->buffer, 0, $end);
        $this->buffer = substr($this->buffer, $end + 2);

        return $line;
    }

    private function emit(int $length, callable $write): void
    {
        if ($length > 0) {
            $write(substr($this->buffer, 0, $length));
            $this->buffer = substr($this->buffer, $length);
        }
    }

    private function readChunk(): bool
    {
        $chunk = fread($this->source, self::CHUNK_SIZE);
        if ($chunk === false) {
            throw new Problem('malformed_request');
        }
        $this->bytesRead += strlen($chunk);
        if ($this->bytesRead > self::MAX_ENVELOPE) {
            throw new Problem('attachment_too_large');
        }
        $this->buffer .= $chunk;

        return $chunk !== '';
    }
}
