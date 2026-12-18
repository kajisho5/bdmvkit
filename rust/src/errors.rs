//! The errors: `BdmvError` (the one bdmvkit raises), an operating system
//! error (Python's OSError, as `open` raises it), and a stand-in for an
//! exception the Python code does not catch (a traceback there).

use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub enum Error {
    /// bdmvkit.errors.BdmvError
    Bdmv(String),
    /// OSError, already in Python's words ("[Errno 2] No such file or directory: 'x'")
    Os(String),
    /// an exception Python would not catch: its type and message
    Uncaught(&'static str, String),
}

pub type Result<T> = std::result::Result<T, Error>;

pub fn bdmv<T>(msg: impl Into<String>) -> Result<T> {
    Err(Error::Bdmv(msg.into()))
}

pub fn uncaught<T>(kind: &'static str, msg: impl Into<String>) -> Result<T> {
    Err(Error::Uncaught(kind, msg.into()))
}

/// IndexError of a bytes object indexed past its end.
pub fn index_error<T>() -> Result<T> {
    uncaught("IndexError", "index out of range")
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Bdmv(m) | Error::Os(m) => write!(f, "{m}"),
            Error::Uncaught(k, m) => write!(f, "{k}: {m}"),
        }
    }
}

impl std::error::Error for Error {}

/// An io::Error as Python's OSError prints it, for the file `path`.
pub fn os_error(e: &std::io::Error, path: &str) -> Error {
    match e.raw_os_error() {
        Some(code) => {
            let text = e.to_string();
            let text = match text.rfind(" (os error ") {
                Some(k) => text[..k].to_string(),
                None => text,
            };
            Error::Os(format!("[Errno {code}] {text}: {}", crate::py::repr_str(path)))
        }
        None => Error::Os(e.to_string()),
    }
}

/// Open a file as Python's open(path, "rb") does: an error for a missing
/// file or a folder.
pub fn open(path: &str) -> Result<std::fs::File> {
    let f = std::fs::File::open(path).map_err(|e| os_error(&e, path))?;
    let meta = f.metadata().map_err(|e| os_error(&e, path))?;
    if meta.is_dir() {
        return Err(os_error(&std::io::Error::from_raw_os_error(21), path)); // EISDIR
    }
    Ok(f)
}

/// f.read(n) of a file: up to `n` bytes, fewer only at its end.
pub fn read_up_to(f: &mut impl std::io::Read, buf: &mut Vec<u8>, n: usize, path: &str) -> Result<()> {
    buf.clear();
    buf.resize(n, 0);
    let mut got = 0;
    while got < n {
        match f.read(&mut buf[got..]) {
            Ok(0) => break,
            Ok(k) => got += k,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(e) => return Err(os_error(&e, path)),
        }
    }
    buf.truncate(got);
    Ok(())
}
