//! URL parsing and normalization. Mirrors `_urls_py.py` function by function.

use std::borrow::Cow;
use std::net::Ipv6Addr;

use crate::Fallbacks;

pub const MAX_URL_LENGTH: usize = 4096;

// ------------------------------------------------------------------------------------------------ splitting

#[derive(Clone, Copy)]
struct Parts<'a> {
    scheme: Option<&'a str>, // any case
    authority: Option<&'a str>,
    path: &'a str,
    query: Option<&'a str>,
    fragment: &'a str,
}

fn longer_than(text: &str, limit: usize) -> bool {
    text.len() > limit && text.chars().count() > limit
}

/// Control characters trimmed, tabs and newlines removed, backslashes before the query turned into slashes.
fn tidy(url: &str) -> Option<Cow<'_, str>> {
    if longer_than(url, 2 * MAX_URL_LENGTH) {
        return None;
    }
    let url = url.trim_matches(|c| c <= ' ');
    let mut tidied = Cow::Borrowed(url);
    if url.bytes().any(|b| matches!(b, b'\t' | b'\n' | b'\r')) {
        tidied = Cow::Owned(url.replace(['\t', '\n', '\r'], ""));
    }
    if longer_than(&tidied, MAX_URL_LENGTH) {
        return None;
    }
    let head = tidied.find(['?', '#']).unwrap_or(tidied.len());
    if tidied[..head].contains('\\') {
        tidied = Cow::Owned(tidied[..head].replace('\\', "/") + &tidied[head..]);
    }
    Some(tidied)
}

fn split(url: &str) -> Parts<'_> {
    let (url, fragment) = url.split_once('#').unwrap_or((url, ""));
    let (mut head, query) = match url.split_once('?') {
        Some((head, query)) => (head, Some(query)),
        None => (url, None),
    };
    let mut scheme = None;
    if let Some((candidate, rest)) = head.split_once(':')
        && candidate.starts_with(|c: char| c.is_ascii_alphabetic())
        && candidate.bytes().all(|b| b.is_ascii_alphanumeric() || b"+.-".contains(&b))
    {
        scheme = Some(candidate);
        head = rest;
    }
    let mut authority = None;
    if let Some(rest) = head.strip_prefix("//") {
        let (host, path) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
        authority = Some(host);
        head = path;
    }
    Parts { scheme, authority, path: head, query, fragment }
}

/// A base URL that is parsed once and used for many references.
pub struct Base(Option<String>);

impl Base {
    pub fn new(url: &str) -> Self {
        Base(tidy(url).map(Cow::into_owned))
    }

    /// (scheme, authority, path, query), or None when this isn't an absolute URL.
    fn parts(&self) -> Option<(&str, &str, &str, Option<&str>)> {
        let parts = split(self.0.as_deref()?);
        Some((parts.scheme?, parts.authority?, parts.path, parts.query))
    }
}

// ------------------------------------------------------------------------------------------------ hosts

/// (canonical host, port). IPv6 hosts keep their brackets.
fn split_authority(authority: &str, fallbacks: &dyn Fallbacks) -> Option<(String, Option<u16>)> {
    let (host, port) = if authority.starts_with('[') {
        let (host, rest) = authority.split_at(authority.find(']')? + 1);
        (host, if rest.is_empty() { "" } else { rest.strip_prefix(':')? })
    } else {
        authority.split_once(':').unwrap_or((authority, ""))
    };
    let host = canonical_host(host, fallbacks)?;
    if port.is_empty() {
        return Some((host, None));
    }
    let mut number = 0u32;
    for b in port.bytes() {
        if !b.is_ascii_digit() {
            return None;
        }
        number = (number * 10 + u32::from(b - b'0')).min(65536);
    }
    (0 < number && number <= 65535).then_some((host, Some(number as u16)))
}

fn canonical_host(host: &str, fallbacks: &dyn Fallbacks) -> Option<String> {
    if longer_than(host, 255) {
        return None;
    }
    if let Some(inner) = host.strip_prefix('[') {
        return canonical_ipv6(inner.strip_suffix(']')?);
    }
    let mut host = if host.is_ascii() { host.to_owned() } else { fallbacks.idna_host(host)? };
    host.make_ascii_lowercase();
    if host.ends_with('.') {
        host.pop();
    }
    let valid_label = |label: &str| {
        (1..=63).contains(&label.len())
            && label.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-' || b == b'_')
    };
    if host.len() > 253 || !host.split('.').all(valid_label) {
        return None;
    }
    let last = host.rsplit('.').next().unwrap_or_default();
    if last.bytes().all(|b| b.is_ascii_digit()) || is_hex_number(last) {
        return canonical_ipv4(&host);
    }
    Some(host)
}

fn is_hex_number(label: &str) -> bool {
    label.strip_prefix("0x").is_some_and(|digits| digits.bytes().all(|b| b.is_ascii_hexdigit()))
}

/// One to four decimal, octal or hexadecimal numbers, the last one filling the remaining bytes.
fn canonical_ipv4(host: &str) -> Option<String> {
    let mut numbers = Vec::new();
    for part in host.split('.') {
        let (digits, radix) = if is_hex_number(part) {
            (&part[2..], 16)
        } else if part.len() > 1 && part.starts_with('0') {
            (part, 8)
        } else {
            (part, 10)
        };
        let mut number = 0u64;
        for c in digits.chars() {
            number = number.saturating_mul(radix.into()).saturating_add(c.to_digit(radix)?.into());
        }
        numbers.push(number);
    }
    let last = numbers.pop()?;
    let count = numbers.len();
    if count > 3 || numbers.iter().any(|&n| n > 255) || last >= 1 << (32 - 8 * count) {
        return None;
    }
    let value = numbers.iter().enumerate().fold(last, |value, (i, n)| value + (n << (24 - 8 * i)));
    Some(std::net::Ipv4Addr::from(value as u32).to_string())
}

fn canonical_ipv6(text: &str) -> Option<String> {
    let groups = text.parse::<Ipv6Addr>().ok()?.segments();
    let (mut best_start, mut best_length, mut start) = (0, 0, None);
    for (i, zero) in groups.iter().map(|&group| group == 0).chain([false]).enumerate() {
        if zero {
            start.get_or_insert(i);
        } else if let Some(first) = start.take()
            && i - first > best_length
        {
            (best_start, best_length) = (first, i - first);
        }
    }
    let join = |groups: &[u16]| groups.iter().map(|g| format!("{g:x}")).collect::<Vec<_>>().join(":");
    if best_length < 2 {
        return Some(format!("[{}]", join(&groups)));
    }
    Some(format!("[{}::{}]", join(&groups[..best_start]), join(&groups[best_start + best_length..])))
}

// ------------------------------------------------------------------------------------------------ paths and queries

const TRACKING_PREFIXES: [&str; 3] = ["utm_", "hsa_", "aspsessionid"];
#[rustfmt::skip]
const TRACKING_PARAMS: &[&str] = &[
    "gclid", "gclsrc", "dclid", "gbraid", "wbraid", "gad_source", "gad_campaignid", "srsltid", "fbclid", "msclkid",
    "yclid", "ysclid", "twclid", "ttclid", "igshid", "igsh", "li_fat_id", "epik", "rb_clickid", "irclickid", "mc_cid",
    "mc_eid", "mkt_tok", "_ga", "_gl", "_hsenc", "_hsmi", "hsctatracking", "vero_id", "vero_conv", "oly_anon_id",
    "oly_enc_id", "wickedid", "_openstat", "_branch_match_id", "jsessionid", "phpsessid", "cftoken", "zenid", "oscsid",
];
const SESSION_PARAMS: [&str; 3] = ["sid", "sessionid", "session_id"];

fn is_unreserved(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"-._~".contains(&b)
}

fn is_clean(b: u8) -> bool {
    is_unreserved(b) || b"!$&'()*+,;=:@/".contains(&b)
}

fn hex(b: u8) -> Option<u8> {
    (b as char).to_digit(16).map(|digit| digit as u8)
}

/// Decode what never needed encoding, upper-case the other escapes, encode everything a URL can't hold.
fn escape(text: &str, in_query: bool) -> Cow<'_, str> {
    if text.bytes().all(is_clean) {
        return Cow::Borrowed(text);
    }
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len() + 16);
    let mut i = 0;
    while i < bytes.len() {
        let mut b = bytes[i];
        i += 1;
        let mut literal = is_clean(b) || (in_query && b == b'?');
        if b == b'%'
            && let (Some(high), Some(low)) =
                (bytes.get(i).copied().and_then(hex), bytes.get(i + 1).copied().and_then(hex))
        {
            b = high << 4 | low;
            i += 2;
            literal = is_unreserved(b);
        }
        if literal {
            out.push(b as char);
        } else {
            out.push('%');
            out.push(HEX[usize::from(b >> 4)] as char);
            out.push(HEX[usize::from(b & 15)] as char);
        }
    }
    Cow::Owned(out)
}

fn remove_session_ids(path: &str) -> String {
    const NAME: &str = ";jsessionid=";
    let mut out = String::with_capacity(path.len());
    let mut rest = path;
    while let Some(at) = rest.find(';') {
        out.push_str(&rest[..at]);
        rest = &rest[at..];
        // `rest` is ASCII here: it went through `escape`.
        if rest.len() >= NAME.len() && rest[..NAME.len()].eq_ignore_ascii_case(NAME) {
            let end = rest[1..].find([';', '/']).map_or(rest.len(), |i| i + 1);
            rest = &rest[end..];
        } else {
            out.push(';');
            rest = &rest[1..];
        }
    }
    out + rest
}

fn remove_dot_segments(path: Cow<'_, str>) -> Cow<'_, str> {
    if !path.contains("/.") {
        return path;
    }
    let mut segments: Vec<&str> = Vec::new();
    let mut parts = path[1..].split('/').peekable();
    while let Some(part) = parts.next() {
        match part {
            "." => {}
            ".." => {
                segments.pop();
            }
            _ => {
                segments.push(part);
                continue;
            }
        }
        if parts.peek().is_none() {
            segments.push("");
        }
    }
    Cow::Owned(format!("/{}", segments.join("/")))
}

fn is_tracking(pair: &str) -> bool {
    let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
    let has_prefix =
        |prefix: &str| name.get(..prefix.len()).is_some_and(|start| start.eq_ignore_ascii_case(prefix));
    if TRACKING_PREFIXES.iter().any(|prefix| has_prefix(prefix)) {
        return true;
    }
    if TRACKING_PARAMS.iter().any(|known| name.eq_ignore_ascii_case(known)) {
        return true;
    }
    SESSION_PARAMS.iter().any(|known| name.eq_ignore_ascii_case(known))
        && value.len() >= 32
        && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn clean_query(query: &str) -> String {
    let mut pairs: Vec<&str> =
        query.split('&').filter(|pair| !pair.is_empty() && !is_tracking(pair)).collect();
    pairs.sort_by_key(|pair| pair.split_once('=').map_or(*pair, |(name, _)| name)); // stable
    pairs.join("&")
}

// ------------------------------------------------------------------------------------------------ normalizing

/// Absolute http(s) URL in canonical form. See `normalize_url` in urls.py for the rules.
pub fn normalize(url: &str, base: Option<&Base>, fallbacks: &dyn Fallbacks) -> Option<String> {
    canonicalize(url, base, true, fallbacks)
}

/// Like `normalize`, but keeps every query parameter in its place.
pub fn resolve(url: &str, base: Option<&Base>, fallbacks: &dyn Fallbacks) -> Option<String> {
    canonicalize(url, base, false, fallbacks)
}

fn canonicalize(url: &str, base: Option<&Base>, clean: bool, fallbacks: &dyn Fallbacks) -> Option<String> {
    let tidied = tidy(url)?;
    let parts = split(&tidied);
    let (scheme, authority, mut path, mut query) = match (parts.scheme, parts.authority) {
        (Some(scheme), Some(authority)) => (scheme, authority, Cow::Borrowed(parts.path), parts.query),
        (Some(_), None) => return None,
        (None, authority) => {
            let (base_scheme, base_authority, base_path, base_query) = base?.parts()?;
            match authority {
                Some(authority) => (base_scheme, authority, Cow::Borrowed(parts.path), parts.query),
                None if parts.path.is_empty() => {
                    (base_scheme, base_authority, Cow::Borrowed(base_path), parts.query.or(base_query))
                }
                None if parts.path.starts_with('/') => {
                    (base_scheme, base_authority, Cow::Borrowed(parts.path), parts.query)
                }
                None => {
                    let directory = &base_path[..base_path.rfind('/').map_or(0, |i| i + 1)];
                    (
                        base_scheme,
                        base_authority,
                        Cow::Owned(format!("{directory}{}", parts.path)),
                        parts.query,
                    )
                }
            }
        }
    };
    let (scheme, default_port) = if scheme.eq_ignore_ascii_case("https") {
        ("https", 443)
    } else if scheme.eq_ignore_ascii_case("http") {
        ("http", 80)
    } else {
        return None;
    };
    if authority.is_empty() || authority.contains('@') {
        return None;
    }
    let (host, port) = split_authority(authority, fallbacks)?;

    if let Cow::Owned(escaped) = escape(&path, false) {
        path = Cow::Owned(escaped);
    }
    if !path.starts_with('/') {
        path = Cow::Owned(format!("/{path}"));
    }
    if clean && path.contains(';') {
        path = Cow::Owned(remove_session_ids(&path));
    }
    let mut query = escape(query.take().unwrap_or(""), true);
    if clean && !query.is_empty() {
        query = Cow::Owned(clean_query(&query));
    }

    let mut result = format!("{scheme}://{host}");
    if let Some(port) = port
        && port != default_port
    {
        result.push_str(&format!(":{port}"));
    }
    result.push_str(&remove_dot_segments(path));
    if !query.is_empty() {
        result.push('?');
        result.push_str(&query);
    }
    if parts.fragment.len() > 1 && parts.fragment.starts_with('!') {
        result.push('#');
        result.push_str(&escape(parts.fragment, true));
    }
    (result.len() <= MAX_URL_LENGTH).then_some(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::Stub;

    fn norm(url: &str) -> Option<String> {
        normalize(url, None, &Stub)
    }

    fn join(url: &str, base: &str) -> Option<String> {
        normalize(url, Some(&Base::new(base)), &Stub)
    }

    #[test]
    fn canonical_form() {
        for (url, expected) in [
            ("HTTP://Example.COM:80", "http://example.com/"),
            ("https://example.com:443/a/../b/./c/", "https://example.com/b/c/"),
            ("https://example.com:8443/", "https://example.com:8443/"),
            ("https://example.com./#top", "https://example.com/"),
            ("https://example.com/#!/route", "https://example.com/#!/route"),
            ("https://example.com/%7euser/%c3%a9/é", "https://example.com/~user/%C3%A9/%C3%A9"),
            ("https://example.com/100%", "https://example.com/100%25"),
            ("https://example.com/?b=2&a=1&utm_source=x&GCLID=y&b=1", "https://example.com/?a=1&b=2&b=1"),
            ("https://example.com/p;JSESSIONID=1a;v=2/x", "https://example.com/p;v=2/x"),
            ("https:\\\\example.com\\a", "https://example.com/a"),
            (" \n https://exa\tmple.com/ ", "https://example.com/"),
            ("https://münchen.de/", "https://xn--mnchen-3ya.de/"),
            ("http://0x7f.1/", "http://127.0.0.1/"),
            ("http://2130706433/", "http://127.0.0.1/"),
            ("http://0177.0.0.01/", "http://127.0.0.1/"),
            ("http://[0:0:0:0:0:FFFF:127.0.0.1]/", "http://[::ffff:7f00:1]/"),
            ("http://[1:0:0:2:0:0:0:3]/", "http://[1:0:0:2::3]/"),
        ] {
            assert_eq!(norm(url).as_deref(), Some(expected), "{url}");
            assert_eq!(norm(expected).as_deref(), Some(expected), "not stable: {expected}");
        }
    }

    #[test]
    fn unusable() {
        for url in [
            "",
            "example.com",
            "/a",
            "mailto:a@example.com",
            "javascript:alert(1)",
            "ftp://example.com/",
            "http://",
            "http:///path",
            "http:example.com",
            "http://user:pw@example.com/",
            "http://a..b/",
            "http://a b/",
            "http://example.com:0/",
            "http://example.com:65536/",
            "http://example.com:8a/",
            "http://256.1.1.1/",
            "http://1.2.3.4.5/",
            "http://08.1.1.1/",
            "http://[::1/",
            "http://[fe80::1%25eth0]/",
            "http://%31.com/",
        ] {
            assert_eq!(norm(url), None, "{url}");
        }
    }

    #[test]
    fn relative_references() {
        let base = "https://example.com/a/b?q=1#frag";
        for (url, expected) in [
            ("", "https://example.com/a/b?q=1"),
            ("#x", "https://example.com/a/b?q=1"),
            ("?p=2", "https://example.com/a/b?p=2"),
            ("c", "https://example.com/a/c"),
            ("../../../c", "https://example.com/c"),
            ("/c", "https://example.com/c"),
            ("//other.example/c", "https://other.example/c"),
        ] {
            assert_eq!(join(url, base).as_deref(), Some(expected), "{url}");
        }
        assert_eq!(join("c", "https://example.com").as_deref(), Some("https://example.com/c"));
        assert_eq!(join("c", "not a url"), None);
    }

    #[test]
    fn redirects_keep_their_query() {
        let url = "https://example.com/?b=1&a=2&utm_source=x";
        assert_eq!(resolve(url, None, &Stub).as_deref(), Some(url));
    }

    #[test]
    fn session_values() {
        let token = "0123456789abcdef0123456789abcdef";
        assert_eq!(
            norm(&format!("https://example.com/?sid={token}")).as_deref(),
            Some("https://example.com/")
        );
        assert_eq!(norm("https://example.com/?sid=42").as_deref(), Some("https://example.com/?sid=42"));
    }

    #[test]
    fn length_limit() {
        assert!(norm(&format!("https://example.com/{}", "a".repeat(4000))).is_some());
        assert!(norm(&format!("https://example.com/{}", "a".repeat(5000))).is_none());
        assert!(norm(&format!("https://example.com/{}", "é".repeat(2000))).is_none());
    }
}
