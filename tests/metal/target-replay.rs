// SPDX-License-Identifier: BSD-2-Clause-Patent
// Appended only to a disposable copy of memory/targets.rs. No real Vulkan
// device or driver is loaded. The two entry points are the only Vulkan calls
// the allocator needs for these unmapped, private, non-addressed image blocks.
#[test]
fn target_allocator_replay() {
    use crate::memory::{Memory, allocate_image, allocate_image_apart, allocate_target};
    use ash::vk::{self, Handle};
    use std::sync::Mutex;
    static MADE: AtomicU64 = AtomicU64::new(0);
    static FREED: AtomicU64 = AtomicU64::new(0);
    static FORCE_OOM: AtomicBool = AtomicBool::new(false);
    static LIVE: AtomicU64 = AtomicU64::new(0);
    unsafe extern "system" fn alloc(
        _: vk::Device,
        _: *const vk::MemoryAllocateInfo<'_>,
        _: *const vk::AllocationCallbacks<'_>,
        out: *mut vk::DeviceMemory,
    ) -> vk::Result {
        if FORCE_OOM.swap(false, Relaxed) {
            return vk::Result::ERROR_OUT_OF_DEVICE_MEMORY;
        }
        let id = MADE.fetch_add(1, Relaxed) + 1;
        LIVE.fetch_or(1 << id, Relaxed);
        // SAFETY: ash supplies writable storage on successful allocation.
        unsafe {
            *out = vk::DeviceMemory::from_raw(id);
        }
        vk::Result::SUCCESS
    }
    unsafe extern "system" fn free(
        _: vk::Device,
        m: vk::DeviceMemory,
        _: *const vk::AllocationCallbacks<'_>,
    ) {
        let bit = 1u64 << m.as_raw();
        if LIVE.fetch_and(!bit, Relaxed) & bit != 0 {
            FREED.fetch_add(1, Relaxed);
        }
    }
    // SAFETY: the signatures match VkAllocateMemory / VkFreeMemory, all
    // other entry points are unresolved and no handles leave this test.
    let device = unsafe {
        ash::Device::load_with(
            |name| match name.to_bytes() {
                b"vkAllocateMemory" => alloc as *const _,
                b"vkFreeMemory" => free as *const _,
                _ => std::ptr::null(),
            },
            vk::Device::from_raw(9),
        )
    };
    let mut props = vk::PhysicalDeviceMemoryProperties::default();
    props.memory_type_count = 2;
    props.memory_types[0].property_flags = vk::MemoryPropertyFlags::DEVICE_LOCAL;
    props.memory_types[1].property_flags = vk::MemoryPropertyFlags::DEVICE_LOCAL;
    let state = Mutex::new(Memory::new(&props, 1 << 30, false, true, vec![0]));
    let req = vk::MemoryRequirements {
        size: 32252 << 10,
        alignment: 4096,
        memory_type_bits: 1,
    };
    let private = MemoryClass::Private;
    let place = |r: &vk::MemoryRequirements| allocate_target(&state, &device, r, private).unwrap();
    let done = |p| state.lock().unwrap().free_target(&device, &p);
    done(place(&req));
    assert_eq!(FREED.load(Relaxed), 1);
    fyde_target_enable();
    let a = place(&req);
    let b = place(&req);
    assert_ne!(a.memory, b.memory);
    let expected = a.memory;
    done(a);
    assert_eq!(fyde_target_stat(2), 32);
    for _ in 0..1000 {
        let c = place(&req);
        assert_eq!(c.memory, expected);
        assert_eq!(c.offset, 0);
        assert_ne!(c.memory, b.memory);
        assert_ne!(LIVE.load(Relaxed) & (1 << c.memory.as_raw()), 0);
        assert_ne!(LIVE.load(Relaxed) & (1 << b.memory.as_raw()), 0);
        done(c);
    }
    assert_eq!(fyde_target_stat(0), 1000);
    assert_eq!(MADE.load(Relaxed), 3);
    assert_eq!(state.lock().unwrap().allocated(), req.size * 3);
    for other in [allocate_image_apart, allocate_image] {
        let x = other(&state, &device, &req, private).unwrap();
        assert_ne!(x.memory, expected);
        done(x);
    }
    assert_eq!(FREED.load(Relaxed), 3);
    done(b);
    assert_eq!(fyde_target_stat(2), 64);
    FORCE_OOM.store(true, Relaxed);
    let y = place(&vk::MemoryRequirements {
        memory_type_bits: 2,
        ..req
    });
    assert_eq!(fyde_target_stat(2), 0);
    assert_eq!(fyde_target_stat(4), 1);
    assert_eq!(FREED.load(Relaxed), 5);
    done(y);
    state.lock().unwrap().destroy(&device);
    assert_eq!(MADE.load(Relaxed), 6);
    assert_eq!(MADE.load(Relaxed), FREED.load(Relaxed));
    assert_eq!(LIVE.load(Relaxed), 0);
    assert_eq!(fyde_target_stat(2), 0);
    println!(
        "PASS target_allocator_replay hit={} actual_allocations={} freed={} oom={}",
        fyde_target_stat(0),
        MADE.load(Relaxed),
        FREED.load(Relaxed),
        fyde_target_stat(4)
    );
}
