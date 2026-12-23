//! SimHash over three-word shingles, and search for near-duplicates among many hashes.

use blake2b_simd::many::{HashManyJob, hash_many};

/// How many shingles are hashed together, a multiple of what one AVX2 round takes.
const BATCH: usize = 32;

enum Class {
    Separator,
    Word,
    /// Scripts written without spaces: every character counts as a word.
    Single,
}

/// Fixed ranges, the same as in `_urls_py.py`, so results don't depend on a Unicode version.
fn classify(c: char) -> Class {
    match c as u32 {
        0x30..=0x39 | 0x41..=0x5A | 0x61..=0x7A => Class::Word,
        0x00..=0xBF
        | 0x1680
        | 0x2000..=0x2BFF
        | 0x3000..=0x303F
        | 0xE000..=0xF8FF
        | 0xFE00..=0xFE6F
        | 0xFEFF..=0xFF0F
        | 0xFF1A..=0xFF20
        | 0xFF3B..=0xFF40
        | 0xFF5B..=0xFF65
        | 0xFFF0..=0xFFFF
        | 0x1F000..=0x1FAFF => Class::Separator,
        0x0E00..=0x0EFF
        | 0x1000..=0x109F
        | 0x1780..=0x17FF
        | 0x3040..=0x30FF
        | 0x3100..=0x312F
        | 0x3400..=0x4DBF
        | 0x4E00..=0x9FFF
        | 0xF900..=0xFAFF
        | 0x20000..=0x3FFFF => Class::Single,
        _ => Class::Word,
    }
}

fn words(text: &str) -> Vec<&str> {
    let mut words = Vec::with_capacity(text.len() / 6);
    let mut start = None;
    for (at, c) in text.char_indices() {
        match classify(c) {
            Class::Word => {
                start.get_or_insert(at);
            }
            class => {
                if let Some(start) = start.take() {
                    words.push(&text[start..at]);
                }
                if matches!(class, Class::Single) {
                    words.push(&text[at..at + c.len_utf8()]);
                }
            }
        }
    }
    if let Some(start) = start {
        words.push(&text[start..]);
    }
    words
}

pub fn simhash64(text: &str) -> i64 {
    let text = text.to_ascii_lowercase();
    let words = words(&text);
    if words.is_empty() {
        return 0;
    }
    let mut params = blake2b_simd::Params::new();
    params.hash_length(8);
    let shingles: Vec<&[&str]> = if words.len() < 3 { vec![&words] } else { words.windows(3).collect() };
    let mut counts = [0u32; 64];
    let mut buffer = Vec::new();
    for batch in shingles.chunks(BATCH) {
        buffer.clear();
        let mut ends = [0; BATCH];
        for (shingle, end) in batch.iter().zip(&mut ends) {
            for (i, word) in shingle.iter().enumerate() {
                if i > 0 {
                    buffer.push(b' ');
                }
                buffer.extend_from_slice(word.as_bytes());
            }
            *end = buffer.len();
        }
        let mut start = 0;
        let mut jobs: Vec<HashManyJob> = Vec::with_capacity(BATCH);
        for &end in &ends[..batch.len()] {
            jobs.push(HashManyJob::new(&params, &buffer[start..end]));
            start = end;
        }
        hash_many(jobs.iter_mut());
        for job in &jobs {
            let hash =
                job.to_hash().as_bytes().iter().rev().fold(0u64, |value, &b| value << 8 | u64::from(b));
            for (bit, count) in counts.iter_mut().enumerate() {
                *count += (hash >> bit & 1) as u32;
            }
        }
    }
    let half = shingles.len() as u64;
    let bits = counts.iter().enumerate().filter(|&(_, &count)| 2 * u64::from(count) > half);
    bits.fold(0u64, |value, (bit, _)| value | 1 << bit) as i64
}

fn close(a: i64, b: i64, max_distance: i64) -> bool {
    i64::from((a ^ b).count_ones()) <= max_distance
}

pub fn near_duplicates(target: i64, hashes: &[i64], max_distance: i64) -> Vec<usize> {
    let matches = hashes.iter().enumerate().filter(|&(_, &other)| close(target, other, max_distance));
    matches.map(|(i, _)| i).collect()
}

/// Hashes within d bits share at least one of d + 1 bands, so only those that share a band are compared.
pub fn near_duplicate_pairs(hashes: &[i64], max_distance: i64) -> Vec<(usize, usize)> {
    if max_distance < 0 {
        return Vec::new();
    }
    let masks: Vec<i64> = if max_distance >= 64 {
        vec![0]
    } else {
        let bands = (max_distance + 1).min(64) as u32;
        let below = |edge: u32| if edge == 64 { u64::MAX } else { (1 << edge) - 1 };
        (0..bands).map(|band| (below((band + 1) * 64 / bands) & !below(band * 64 / bands)) as i64).collect()
    };
    let mut pairs = Vec::new();
    for (band, &mask) in masks.iter().enumerate() {
        let mut keyed: Vec<(i64, usize)> =
            hashes.iter().enumerate().map(|(i, hash)| (hash & mask, i)).collect();
        keyed.sort_unstable();
        for bucket in keyed.chunk_by(|a, b| a.0 == b.0) {
            for (position, &(_, i)) in bucket.iter().enumerate() {
                for &(_, j) in &bucket[position + 1..] {
                    // A pair that shares an earlier band was found there already.
                    let first = |mask: &i64| (hashes[i] ^ hashes[j]) & mask != 0;
                    if close(hashes[i], hashes[j], max_distance) && masks[..band].iter().all(first) {
                        pairs.push((i, j));
                    }
                }
            }
        }
    }
    pairs.sort_unstable();
    pairs
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_words() {
        assert_eq!(words("a_b  c-1é\u{a0}x"), ["a", "b", "c", "1é", "x"]);
        assert_eq!(words("日本語 text"), ["日", "本", "語", "text"]);
        assert!(words(" \t…—🎉").is_empty());
    }

    #[test]
    fn similar_texts_are_close() {
        let words: Vec<String> = (0..400).map(|i| format!("word{}", i * i % 251)).collect();
        let text = words.join(" ");
        let edited = text.replacen("word49 ", "changed ", 1);
        assert_eq!(simhash64(&text), simhash64(&text.to_uppercase()));
        assert!((simhash64(&text) ^ simhash64(&edited)).count_ones() <= 6);
        assert_eq!(simhash64("..."), 0);
    }

    #[test]
    fn banding_finds_what_brute_force_finds() {
        let mut state = 7u64;
        let mut hashes: Vec<i64> = Vec::new();
        for i in 0..400 {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            let near =
                if i % 4 == 3 { hashes[i - 3] ^ (1 << (state >> 58)) ^ (1 << (state >> 52 & 63)) } else { 0 };
            hashes.push(if near == 0 { state as i64 } else { near });
        }
        for distance in [0, 1, 2, 3, 7, 30, 63, 64, 100] {
            let mut expected = Vec::new();
            for i in 0..hashes.len() {
                for j in i + 1..hashes.len() {
                    if close(hashes[i], hashes[j], distance) {
                        expected.push((i, j));
                    }
                }
            }
            assert_eq!(near_duplicate_pairs(&hashes, distance), expected, "distance {distance}");
        }
        assert!(near_duplicate_pairs(&hashes, -1).is_empty());
    }
}
