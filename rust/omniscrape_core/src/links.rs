//! Link extraction with the tokenizer rules of the HTML standard, without building a tree.

use std::borrow::Cow;
use std::collections::HashSet;

use memchr::{memchr, memchr_iter, memmem};

use crate::Fallbacks;
use crate::url::{Base, normalize, resolve};

const RAW_TEXT: [&str; 8] = ["script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes"];

fn is_space(b: u8) -> bool {
    matches!(b, b'\t' | b'\n' | 0x0C | b'\r' | b' ')
}

struct Attribute<'a> {
    name: &'a str,
    value: &'a str,
}

/// Reads one attribute at a time. After the last one, `position` is behind the closing ">".
struct Attributes<'a> {
    markup: &'a str,
    position: usize,
    /// False when the document ended inside the tag. As in the standard, everything after the "<" is lost then.
    complete: bool,
}

impl<'a> Attributes<'a> {
    fn skip(&mut self, wanted: impl Fn(u8) -> bool) -> Option<u8> {
        let bytes = self.markup.as_bytes();
        while let Some(&b) = bytes.get(self.position) {
            if !wanted(b) {
                return Some(b);
            }
            self.position += 1;
        }
        None
    }
}

impl<'a> Iterator for Attributes<'a> {
    type Item = Attribute<'a>;

    fn next(&mut self) -> Option<Attribute<'a>> {
        if self.skip(|b| is_space(b) || b == b'/')? == b'>' {
            self.position += 1;
            self.complete = true;
            return None;
        }
        let start = self.position;
        self.position += 1; // even when it is "="
        self.skip(|b| !is_space(b) && !matches!(b, b'/' | b'>' | b'='))?;
        let name = &self.markup[start..self.position];
        if self.skip(is_space)? != b'=' {
            return Some(Attribute { name, value: "" });
        }
        self.position += 1;
        let quote = self.skip(is_space)?;
        if quote == b'"' || quote == b'\'' {
            let start = self.position + 1;
            let length = memchr(quote, &self.markup.as_bytes()[start..])?;
            self.position = start + length + 1;
            return Some(Attribute { name, value: &self.markup[start..start + length] });
        }
        let start = self.position;
        self.skip(|b| !is_space(b) && b != b'>')?;
        Some(Attribute { name, value: &self.markup[start..self.position] })
    }
}

/// Position behind `<!-- ... -->`, given the position behind the opening.
fn skip_comment(markup: &str, position: usize) -> Option<usize> {
    let rest = &markup.as_bytes()[position..];
    for abrupt in [&b">"[..], b"->"] {
        if rest.starts_with(abrupt) {
            return Some(position + abrupt.len());
        }
    }
    let end =
        memchr_iter(b'>', rest).find(|&at| rest[..at].ends_with(b"--") || rest[..at].ends_with(b"--!"))?;
    Some(position + end + 1)
}

/// Position of the `</name` that ends a raw text element.
fn find_raw_text_end(markup: &str, position: usize, name: &str) -> Option<usize> {
    let bytes = markup.as_bytes();
    let mut from = position;
    loop {
        let at = from + memmem::find(&bytes[from..], b"</")?;
        let end = at + 2 + name.len();
        if bytes.get(at + 2..end)?.eq_ignore_ascii_case(name.as_bytes())
            && bytes.get(end).is_some_and(|&b| is_space(b) || b == b'/' || b == b'>')
        {
            return Some(at);
        }
        from = at + 2;
    }
}

/// Character references in an attribute. `&amp;` and things that only look like references are handled here.
fn decode<'a>(value: &'a str, fallbacks: &dyn Fallbacks) -> Cow<'a, str> {
    let bytes = value.as_bytes();
    let Some(first) = memchr(b'&', bytes) else { return Cow::Borrowed(value) };
    let mut out = String::with_capacity(value.len());
    out.push_str(&value[..first]);
    let mut at = first;
    loop {
        // bytes[at] is "&"
        let rest = &value[at + 1..];
        let name = rest.bytes().take_while(u8::is_ascii_alphanumeric).count();
        let next = if rest.starts_with("amp;") {
            out.push('&');
            at + 5
        } else if (name == 0 && !rest.starts_with('#')) || rest[name..].starts_with('=') {
            out.push_str(&value[at..at + 1 + name]);
            at + 1 + name
        } else {
            return Cow::Owned(fallbacks.decode_attribute(value));
        };
        match memchr(b'&', &bytes[next..]) {
            Some(offset) => {
                out.push_str(&value[next..next + offset]);
                at = next + offset;
            }
            None => {
                out.push_str(&value[next..]);
                return Cow::Owned(out);
            }
        }
    }
}

fn has_next_token(rel: &str) -> bool {
    rel.is_ascii() && rel.split(|c: char| is_space(c as u8)).any(|token| token.eq_ignore_ascii_case("next"))
}

/// (href of the first `<base>`, link targets).
fn link_targets<'a>(markup: &'a str, fallbacks: &dyn Fallbacks) -> (Option<Cow<'a, str>>, Vec<Cow<'a, str>>) {
    let bytes = markup.as_bytes();
    let mut base = None;
    let mut targets = Vec::new();
    let mut templates = 0usize;
    let mut position = 0;
    while let Some(offset) = memchr(b'<', &bytes[position..]) {
        let open = position + offset;
        let (closing, name_start) = match bytes.get(open + 1) {
            Some(b'/') => (true, open + 2),
            _ => (false, open + 1),
        };
        if !bytes.get(name_start).is_some_and(u8::is_ascii_alphabetic) {
            let after = match bytes.get(open + 1) {
                Some(b'!') if bytes[open + 2..].starts_with(b"--") => skip_comment(markup, open + 4),
                Some(b'!' | b'?' | b'/') => memchr(b'>', &bytes[open + 2..]).map(|i| open + 3 + i),
                _ => Some(open + 1), // a lone "<" is text
            };
            match after {
                Some(after) => position = after,
                None => break,
            }
            continue;
        }
        let name_end = bytes[name_start..].iter().position(|&b| is_space(b) || b == b'/' || b == b'>');
        let Some(name_end) = name_end.map(|length| name_start + length) else { break };
        let name = &markup[name_start..name_end];
        let is = |tag: &str| name.eq_ignore_ascii_case(tag);
        let mut attributes = Attributes { markup, position: name_end, complete: false };

        let is_link = !closing && (is("a") || is("area") || is("link") || is("base"));
        let (mut href, mut rel) = (None, None);
        for attribute in &mut attributes {
            if is_link && attribute.name.eq_ignore_ascii_case("href") {
                href.get_or_insert(attribute.value);
            } else if is_link && attribute.name.eq_ignore_ascii_case("rel") {
                rel.get_or_insert(attribute.value);
            }
        }
        if !attributes.complete {
            break;
        }
        position = attributes.position;

        if is("template") {
            templates = if closing { templates.saturating_sub(1) } else { templates + 1 };
        } else if closing {
            continue;
        } else if is("plaintext") {
            break;
        } else if is_link {
            let Some(href) = href.filter(|_| templates == 0) else { continue };
            if is("base") {
                if base.is_none() {
                    base = Some(decode(href, fallbacks));
                }
            } else if !is("link") || has_next_token(&decode(rel.unwrap_or(""), fallbacks)) {
                targets.push(decode(href, fallbacks));
            }
        } else if let Some(tag) = RAW_TEXT.iter().find(|tag| is(tag)) {
            match find_raw_text_end(markup, position, tag) {
                Some(end) => position = end,
                None => break,
            }
        }
    }
    (base, targets)
}

/// Normalized, unique links in document order.
pub fn extract(markup: &str, base_url: &str, fallbacks: &dyn Fallbacks) -> Vec<String> {
    let (base, targets) = link_targets(markup, fallbacks);
    let document = Base::new(base_url);
    let base = base
        .and_then(|href| resolve(&href, Some(&document), fallbacks))
        .map_or(document, |url| Base::new(&url));
    let mut seen = HashSet::with_capacity(targets.len());
    let mut links = Vec::with_capacity(targets.len());
    for target in targets {
        if let Some(url) = normalize(&target, Some(&base), fallbacks)
            && seen.insert(url.clone())
        {
            links.push(url);
        }
    }
    links
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::Stub;

    fn links(markup: &str) -> Vec<String> {
        let prefix = "https://example.com";
        extract(markup, "https://example.com/dir/page", &Stub)
            .into_iter()
            .map(|url| url.strip_prefix(prefix).map(str::to_owned).unwrap_or(url))
            .collect()
    }

    #[test]
    fn finds_links_in_order() {
        let markup = r#"<a href="/b">b</a><A HREF='a'>a</A><area href=c><a name=x><a href="/b#frag">again</a>
            <link rel="stylesheet" href="s.css"><link rel="prefetch NEXT" href="?page=2">"#;
        assert_eq!(links(markup), ["/b", "/dir/a", "/dir/c", "/dir/page?page=2"]);
    }

    #[test]
    fn ignores_what_is_not_markup() {
        let markup = r#"<!-- <a href=1> --><script>"<a href=2>"</script><title><a href=3></title><!--><a href=4>
            <template><a href=5></template><p title='<a href=6>'></p><style></styles><a href=7></style>< a href=8>
            <?php <a href=9> ?><textarea><a href=10></TEXTAREA ><a href=11>"#;
        assert_eq!(links(markup), ["/dir/4", "/dir/11"]);
    }

    #[test]
    fn unfinished_markup_ends_the_document() {
        for markup in
            ["<a href=1", "<a href=\"1>", "<!-- <a href=1>", "<script><a href=1>", "<", "</", "<!", "<a"]
        {
            assert_eq!(links(&format!("<a href=0>{markup}")), ["/dir/0"], "{markup}");
        }
    }

    #[test]
    fn first_attribute_wins_and_references_are_decoded() {
        assert_eq!(
            links("<a href=1 href=2><a/href=3/><a =x href = \"4\"title>"),
            ["/dir/1", "/dir/3/", "/dir/4"]
        );
        assert_eq!(links("<a href='?b=1&amp;a=2&copy=3&'>"), ["/dir/page?a=2&b=1&copy=3"]);
        assert_eq!(links("<a href='&sol;x&amp;y'>"), ["/x&y"]);
    }

    #[test]
    fn base_applies_to_the_whole_document() {
        let markup = "<a href=x><base target=_top><base href=/root/><base href=/other/><a href=y>";
        assert_eq!(links(markup), ["/root/x", "/root/y"]);
        assert_eq!(links("<base href='javascript:0'><a href=x>"), ["/dir/x"]);
    }
}
