//! Native half of `omniscrape.net.urls`. The Python half is `backend/omniscrape/net/_urls_py.py`, and both have to return
//! the same results for every input: change them together and raise `SEMANTICS` in both.

pub mod links;
pub mod simhash;
pub mod url;

use std::collections::HashSet;

/// For the rare inputs that need Unicode or entity tables. Python supplies them, so versions can't drift apart.
pub trait Fallbacks: Sync {
    fn idna_host(&self, host: &str) -> Option<String>;
    fn decode_attribute(&self, value: &str) -> String;
}

/// BLAKE2b-128 in hex, the same as `hashlib.blake2b(data, digest_size=16).hexdigest()`.
pub fn hash128(data: &[u8]) -> String {
    blake2b_simd::Params::new().hash_length(16).hash(data).to_hex().to_string()
}

pub fn normalize_many(
    urls: &[String],
    base: Option<&str>,
    fallbacks: &dyn Fallbacks,
) -> Vec<(String, String)> {
    let base = base.map(url::Base::new);
    let mut seen = HashSet::with_capacity(urls.len());
    let mut unique = Vec::with_capacity(urls.len());
    for candidate in urls {
        if let Some(normalized) = url::normalize(candidate, base.as_ref(), fallbacks)
            && seen.insert(normalized.clone())
        {
            let hash = hash128(normalized.as_bytes());
            unique.push((normalized, hash));
        }
    }
    unique
}

#[pyo3::pymodule]
mod omniscrape_core {
    use pyo3::prelude::*;
    use pyo3::sync::PyOnceLock;

    use crate::{Fallbacks, links, simhash, url};

    /// Must equal `SEMANTICS` in `_urls_py.py`, or Python refuses to use this module.
    #[pymodule_export]
    const SEMANTICS: u32 = 1;

    static CALLBACKS: PyOnceLock<(Py<PyAny>, Py<PyAny>)> = PyOnceLock::new();

    struct PythonFallbacks;

    impl Fallbacks for PythonFallbacks {
        fn idna_host(&self, host: &str) -> Option<String> {
            Python::attach(|py| {
                let (idna_host, _) = CALLBACKS.get(py)?;
                idna_host.bind(py).call1((host,)).ok()?.extract().ok()?
            })
        }

        fn decode_attribute(&self, value: &str) -> String {
            Python::attach(|py| {
                let (_, decode_attribute) = CALLBACKS.get(py)?;
                decode_attribute.bind(py).call1((value,)).ok()?.extract().ok()
            })
            .unwrap_or_else(|| value.to_owned())
        }
    }

    /// Called once by `omniscrape.net.urls`. Later calls change nothing.
    #[pyfunction]
    fn set_fallbacks(py: Python<'_>, idna_host: Py<PyAny>, decode_attribute: Py<PyAny>) {
        let _ = CALLBACKS.set(py, (idna_host, decode_attribute));
    }

    // One URL takes about a microsecond, less than handing the GIL over would cost.
    #[pyfunction]
    #[pyo3(signature = (url, base=None))]
    fn normalize_url(url: &str, base: Option<&str>) -> Option<String> {
        let base = base.map(url::Base::new);
        url::normalize(url, base.as_ref(), &PythonFallbacks)
    }

    #[pyfunction]
    #[pyo3(signature = (urls, base=None))]
    fn normalize_many(py: Python<'_>, urls: Vec<String>, base: Option<&str>) -> Vec<(String, String)> {
        py.detach(|| crate::normalize_many(&urls, base, &PythonFallbacks))
    }

    #[pyfunction]
    fn content_hash(py: Python<'_>, data: &[u8]) -> String {
        if data.len() < 4096 {
            return crate::hash128(data); // a URL, done before the GIL would have changed hands
        }
        py.detach(|| crate::hash128(data))
    }

    #[pyfunction]
    fn simhash64(py: Python<'_>, text: &str) -> i64 {
        py.detach(|| simhash::simhash64(text))
    }

    #[pyfunction]
    fn hamming(a: i64, b: i64) -> u32 {
        (a ^ b).count_ones()
    }

    #[pyfunction]
    #[pyo3(signature = (target, hashes, max_distance=3))]
    fn near_duplicates(py: Python<'_>, target: i64, hashes: Vec<i64>, max_distance: i64) -> Vec<usize> {
        py.detach(|| simhash::near_duplicates(target, &hashes, max_distance))
    }

    #[pyfunction]
    #[pyo3(signature = (hashes, max_distance=3))]
    fn near_duplicate_pairs(py: Python<'_>, hashes: Vec<i64>, max_distance: i64) -> Vec<(usize, usize)> {
        py.detach(|| simhash::near_duplicate_pairs(&hashes, max_distance))
    }

    #[pyfunction]
    fn extract_links_fast(py: Python<'_>, html: &str, base_url: &str) -> Vec<String> {
        py.detach(|| links::extract(html, base_url, &PythonFallbacks))
    }
}

#[cfg(test)]
pub(crate) mod testing {
    /// Stands in for Python in unit tests.
    pub struct Stub;

    impl crate::Fallbacks for Stub {
        fn idna_host(&self, host: &str) -> Option<String> {
            (host == "münchen.de").then(|| "xn--mnchen-3ya.de".to_owned())
        }

        fn decode_attribute(&self, value: &str) -> String {
            value.replace("&#38;", "&").replace("&amp;", "&").replace("&sol;", "/")
        }
    }
}

#[cfg(test)]
mod tests {
    use super::testing::Stub;
    use super::*;

    #[test]
    fn hash_matches_hashlib() {
        assert_eq!(hash128(b""), "cae66941d9efbd404e4d88758ea67670");
        assert_eq!(hash128(b"https://example.com/").len(), 32);
    }

    #[test]
    fn batch_keeps_order_and_drops_duplicates() {
        let urls = ["/b?utm_source=x", "/a", "mailto:x@example.com", "/b"].map(String::from);
        let found = normalize_many(&urls, Some("https://example.com/"), &Stub);
        let urls: Vec<_> = found.iter().map(|(url, _)| url.as_str()).collect();
        assert_eq!(urls, ["https://example.com/b", "https://example.com/a"]);
        assert_eq!(found[0].1, hash128(b"https://example.com/b"));
    }
}
