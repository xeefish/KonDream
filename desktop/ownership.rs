use std::fs;
use std::path::{Component, Path};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct FileIdentity {
    pub device: u64,
    pub inode: u64,
    pub size: u64,
    pub mtime_ns: i128,
}

/// Match the exact sorted JSON record written by pet_voice.compact_model.
pub fn marker_matches_identity(contents: &str, kind: &str, identity: FileIdentity) -> bool {
    contents
        == format!(
            "{{\"device\": {}, \"inode\": {}, \"kind\": \"{}\", \"mtime_ns\": {}, \"size\": {}}}\n",
            identity.device, identity.inode, kind, identity.mtime_ns, identity.size
        )
}

fn is_reparse_point(metadata: &fs::Metadata) -> bool {
    if metadata.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
        return metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0;
    }
    #[cfg(not(windows))]
    false
}

fn is_regular_file(path: &Path) -> bool {
    fs::symlink_metadata(path)
        .map(|metadata| metadata.file_type().is_file() && !is_reparse_point(&metadata))
        .unwrap_or(false)
}

/// Verify the existing directory chain from the trusted project root through `parent`.
/// Every component must remain a directory and must not be a symlink, junction, or other
/// reparse point. `strip_prefix` also rejects paths outside the root and `..` escapes.
pub fn safe_directory_chain(root: &Path, parent: &Path) -> bool {
    if !root.is_absolute() || !parent.is_absolute() {
        return false;
    }
    let Ok(relative) = parent.strip_prefix(root) else {
        return false;
    };

    let mut current = root.to_path_buf();
    let check_directory = |path: &Path| {
        fs::symlink_metadata(path)
            .map(|metadata| metadata.file_type().is_dir() && !is_reparse_point(&metadata))
            .unwrap_or(false)
    };
    if !check_directory(&current) {
        return false;
    }
    for component in relative.components() {
        match component {
            Component::Normal(name) => current.push(name),
            _ => return false,
        }
        if !check_directory(&current) {
            return false;
        }
    }
    true
}

/// Delete a file only when its sidecar is an exact ownership record for its current identity.
/// The caller supplies platform-specific identity and deletion operations; inability to
/// identify or atomically delete the checked file means keep.
pub fn remove_if_owned<F, R>(
    project_root: &Path,
    directory: &Path,
    file_name: &str,
    marker_name: &str,
    kind: &str,
    identity_for: F,
    remove_target: R,
) -> bool
where
    F: Fn(&Path) -> Option<FileIdentity>,
    R: Fn(&Path, FileIdentity) -> bool,
{
    if !safe_directory_chain(project_root, directory) {
        return false;
    }
    let target = directory.join(file_name);
    let marker = directory.join(marker_name);
    if !is_regular_file(&target) || !is_regular_file(&marker) {
        return false;
    }
    if !safe_directory_chain(project_root, directory) {
        return false;
    }
    let Some(marker_identity) = identity_for(&marker) else {
        return false;
    };
    if !safe_directory_chain(project_root, directory) || !is_regular_file(&marker) {
        return false;
    }
    let Ok(marker_contents) = fs::read_to_string(&marker) else {
        return false;
    };
    if !safe_directory_chain(project_root, directory) {
        return false;
    }
    let Some(identity) = identity_for(&target) else {
        return false;
    };
    if !marker_matches_identity(&marker_contents, kind, identity) {
        return false;
    }

    // Recheck both pieces immediately before removing anything; fail closed on change.
    if !safe_directory_chain(project_root, directory)
        || !is_regular_file(&target)
        || !is_regular_file(&marker)
        || fs::read_to_string(&marker).ok().as_deref() != Some(marker_contents.as_str())
        || identity_for(&marker) != Some(marker_identity)
        || identity_for(&target) != Some(identity)
    {
        return false;
    }
    if !safe_directory_chain(project_root, directory) || !remove_target(&target, identity) {
        return false;
    }

    // A changed marker is user data; leave it even though the owned target is gone.
    if safe_directory_chain(project_root, directory)
        && is_regular_file(&marker)
        && fs::read_to_string(&marker).ok().as_deref() == Some(marker_contents.as_str())
        && identity_for(&marker) == Some(marker_identity)
    {
        if safe_directory_chain(project_root, directory) {
            let _ = remove_target(&marker, marker_identity);
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT_DIR: AtomicU64 = AtomicU64::new(0);

    fn test_dir() -> std::path::PathBuf {
        let path = std::env::temp_dir().join(format!(
            "kondream-ownership-test-{}-{}",
            std::process::id(),
            NEXT_DIR.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).expect("create isolated test directory");
        path
    }

    fn marker(kind: &str, identity: FileIdentity) -> String {
        format!(
            "{{\"device\": {}, \"inode\": {}, \"kind\": \"{}\", \"mtime_ns\": {}, \"size\": {}}}\n",
            identity.device, identity.inode, kind, identity.mtime_ns, identity.size
        )
    }

    const IDENTITY: FileIdentity = FileIdentity {
        device: 0x12ab_34cd,
        inode: 0x0102_0304_0506_0708,
        size: 4096,
        mtime_ns: 1_798_000_123_456_789_000,
    };

    #[test]
    fn exact_expanded_and_partial_markers_match_file_identity() {
        assert!(marker_matches_identity(
            &marker("expanded", IDENTITY),
            "expanded",
            IDENTITY
        ));
        assert!(marker_matches_identity(
            &marker("partial", IDENTITY),
            "partial",
            IDENTITY
        ));
    }

    #[test]
    fn marker_kind_or_any_identity_field_mismatch_rejects_ownership() {
        let wrong_identities = [
            FileIdentity {
                device: IDENTITY.device + 1,
                ..IDENTITY
            },
            FileIdentity {
                inode: IDENTITY.inode + 1,
                ..IDENTITY
            },
            FileIdentity {
                size: IDENTITY.size + 1,
                ..IDENTITY
            },
            FileIdentity {
                mtime_ns: IDENTITY.mtime_ns + 1,
                ..IDENTITY
            },
        ];
        for wrong in wrong_identities {
            assert!(!marker_matches_identity(
                &marker("expanded", wrong),
                "expanded",
                IDENTITY
            ));
        }
        assert!(!marker_matches_identity(
            &marker("partial", IDENTITY),
            "expanded",
            IDENTITY
        ));
        assert!(!marker_matches_identity(
            "KonDream compact model expansion pending v1\n",
            "expanded",
            IDENTITY
        ));
        assert!(!marker_matches_identity("{}\n", "expanded", IDENTITY));
    }

    #[test]
    fn cleanup_removes_only_files_with_matching_ownership_records() {
        let directory = test_dir();
        for (file_name, marker_name, kind) in [
            (
                "model.safetensors",
                "model.safetensors.kondream-expanded",
                "expanded",
            ),
            (
                "KonDream.partial",
                "KonDream.partial.kondream-managed",
                "partial",
            ),
        ] {
            let target = directory.join(file_name);
            fs::write(&target, b"owned bytes").expect("write owned target");
            fs::write(directory.join(marker_name), marker(kind, IDENTITY))
                .expect("write ownership marker");
            assert!(remove_if_owned(
                &directory,
                &directory,
                file_name,
                marker_name,
                kind,
                |_| Some(IDENTITY),
                |path, _| fs::remove_file(path).is_ok(),
            ));
            assert!(!target.exists());
            assert!(!directory.join(marker_name).exists());
        }
        fs::remove_dir_all(directory).expect("remove test directory");
    }

    #[test]
    fn missing_marker_conservatively_preserves_target() {
        let directory = test_dir();
        let target = directory.join("model.safetensors");
        let marker_path = directory.join("model.safetensors.kondream-expanded");
        fs::write(&target, b"user bytes").expect("write target");

        assert!(!remove_if_owned(
            &directory,
            &directory,
            "model.safetensors",
            "model.safetensors.kondream-expanded",
            "expanded",
            |_| Some(IDENTITY),
            |path, _| fs::remove_file(path).is_ok(),
        ));
        assert!(target.is_file());
        assert!(!marker_path.exists());
        fs::remove_dir_all(directory).expect("remove test directory");
    }

    #[test]
    fn mismatched_marker_preserves_target_and_marker() {
        let directory = test_dir();
        let target = directory.join("model.safetensors");
        let marker_path = directory.join("model.safetensors.kondream-expanded");
        fs::write(&target, b"user bytes").expect("write target");

        fs::write(
            &marker_path,
            marker(
                "expanded",
                FileIdentity {
                    inode: 99,
                    ..IDENTITY
                },
            ),
        )
        .expect("write mismatched marker");
        assert!(!remove_if_owned(
            &directory,
            &directory,
            "model.safetensors",
            "model.safetensors.kondream-expanded",
            "expanded",
            |_| Some(IDENTITY),
            |path, _| fs::remove_file(path).is_ok(),
        ));
        assert!(target.is_file());
        assert!(marker_path.is_file());
        fs::remove_dir_all(directory).expect("remove test directory");
    }

    #[test]
    fn changed_identity_between_checks_preserves_target() {
        let directory = test_dir();
        let target = directory.join("model.safetensors");
        fs::write(&target, b"possibly replaced bytes").expect("write target");
        fs::write(
            directory.join("model.safetensors.kondream-expanded"),
            marker("expanded", IDENTITY),
        )
        .expect("write ownership marker");
        let calls = AtomicU64::new(0);
        assert!(!remove_if_owned(
            &directory,
            &directory,
            "model.safetensors",
            "model.safetensors.kondream-expanded",
            "expanded",
            |path| {
                if path == target {
                    if calls.fetch_add(1, Ordering::Relaxed) == 0 {
                        Some(IDENTITY)
                    } else {
                        Some(FileIdentity {
                            inode: IDENTITY.inode + 1,
                            ..IDENTITY
                        })
                    }
                } else {
                    Some(IDENTITY)
                }
            },
            |path, _| fs::remove_file(path).is_ok(),
        ));
        assert!(target.is_file());
        fs::remove_dir_all(directory).expect("remove test directory");
    }

    #[cfg(unix)]
    #[test]
    fn parent_directory_reparse_point_is_rejected_and_preserves_files() {
        use std::os::unix::fs::symlink;

        let base = test_dir();
        let project_root = base.join("project");
        let nested = project_root.join("models");
        let outside = base.join("outside");
        fs::create_dir(&project_root).expect("create project root");
        fs::create_dir(&nested).expect("create nested project directory");
        fs::create_dir(&outside).expect("create outside directory");
        let target = outside.join("model.safetensors");
        let marker_path = outside.join("model.safetensors.kondream-expanded");
        fs::write(&target, b"owned bytes").expect("write target");
        fs::write(&marker_path, marker("expanded", IDENTITY)).expect("write marker");
        let junction = nested.join("weights-link");
        symlink(&outside, &junction).expect("create parent reparse point");

        assert!(safe_directory_chain(&project_root, &nested));
        assert!(!safe_directory_chain(&project_root, &junction));
        assert!(!safe_directory_chain(&project_root, &outside));
        assert!(!remove_if_owned(
            &project_root,
            &junction,
            "model.safetensors",
            "model.safetensors.kondream-expanded",
            "expanded",
            |_| Some(IDENTITY),
            |path, _| fs::remove_file(path).is_ok(),
        ));
        assert!(target.is_file());
        assert!(marker_path.is_file());
        fs::remove_dir_all(base).expect("remove test directory");
    }
}
