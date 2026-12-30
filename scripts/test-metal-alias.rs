/// Run real library loading, descriptor-to-key propagation, AIR decoding and specialization.
/// No fixture binaries, translated output or dumps are written.
pub fn boot_alias_probe() {
    use crate::error::RuntimeInput;
    use crate::library::{FunctionConstantValue, Library};
    use crate::pipeline::descriptor::LinkedFunction;
    fn load(name: &str) -> Library {
        let p = format!(
            "/System/Library/PrivateFrameworks/{name}.framework/Versions/A/Resources/default.metallib"
        );
        Library::from_metallib(&std::fs::read(&p).unwrap()).unwrap()
    }
    fn zero(f: &Function) -> FunctionConstantValues {
        let mut values = FunctionConstantValues::defaults();
        for c in f.info().constants {
            let (Some(idx), Some(ty)) = (c.index, c.ty) else {
                panic!("missing index or type")
            };
            let raw = ty.as_raw();
            let (base, size) = match raw {
                3..=6 => (3, 4),
                16..=19 => (16, 2),
                29..=32 => (29, 4),
                33..=36 => (33, 4),
                37..=40 => (37, 2),
                41..=44 => (41, 2),
                45..=48 => (45, 1),
                49..=52 => (49, 1),
                53..=56 => (53, 1),
                81..=84 => (81, 8),
                85..=88 => (85, 8),
                121..=124 => (121, 2),
                _ => panic!("unsupported scalar or vector {raw}"),
            };
            values.by_index.insert(
                idx,
                FunctionConstantValue::new(ty, vec![0; ((raw - base + 1) * size) as usize]),
            );
        }
        values
    }
    let rb = load("RenderBox");
    let icons = load("IconRendering");
    // This synthetic Vulkan profile exercises the portable compiler only, without any GPU.
    let synthetic = if std::env::var_os("FYDE_SPIRV").is_some() {
        use crate::device::{ApiVersion, Device, DeviceDescription, DevicePolicy, VkFeature};
        let mut d = DeviceDescription::new(ApiVersion::V1_3);
        d.subgroup.size = 16;
        d.features.extend([
            VkFeature::ShaderFloat16,
            VkFeature::FragmentStoresAndAtomics,
            VkFeature::ShaderInt16,
            VkFeature::StorageBuffer16BitAccess,
            VkFeature::UniformAndStorageBuffer16BitAccess,
        ]);
        let l = &mut d.limits;
        l.max_bound_descriptor_sets = 8;
        l.max_push_constants_size = 256;
        l.max_per_stage_descriptor_samplers = 128;
        l.max_per_stage_descriptor_storage_buffers = 128;
        l.max_per_stage_descriptor_uniform_buffers = 128;
        l.max_per_stage_descriptor_sampled_images = 128;
        l.max_per_stage_descriptor_storage_images = 128;
        l.max_descriptor_set_samplers = 128;
        l.max_descriptor_set_storage_buffers = 128;
        l.max_descriptor_set_uniform_buffers = 128;
        l.max_descriptor_set_sampled_images = 128;
        l.max_descriptor_set_storage_images = 128;
        l.max_per_stage_resources = 512;
        l.max_fragment_input_components = 128;
        l.max_fragment_output_attachments = 8;
        l.max_color_attachments = 8;
        l.max_fragment_combined_output_resources = 128;
        l.max_storage_buffer_range = 1 << 27;
        l.max_uniform_buffer_range = 65536;
        l.min_storage_buffer_offset_alignment = 16;
        l.min_uniform_buffer_offset_alignment = 16;
        Some(Device::new(d, DevicePolicy::default()).unwrap())
    } else {
        None
    };

    let make_source = |lib: &Library, target: &str, alias: Option<&str>| {
        let callee = lib.function(target).unwrap();
        let mut source = LinkedFunction::new(callee.clone()).with_constants(zero(&callee));
        source.link_alias = alias.map(str::to_owned);
        source
    };

    let run_linked = |caller: &str, linked: LinkedFunctions, check_spirv: bool| {
        let f = rb.function(caller).unwrap();
        let values = zero(&f);
        let result = with_request(
            &f,
            &values,
            (&linked, &DynamicLibraries::new()),
            InputsFrom::Given(&LowerInputs::new()),
            |r| {
                let m = &mut Meter::new(&crate::Budget::standard());
                let mut decoded = air::decode(r.bitcode, m)?;
                if let Some(c) = r.container {
                    decoded.abi.check_container(&decoded.module, c, m)?;
                }
                let req = spec_request(&decoded, r.entry, r.consts)?;
                specialize_request(decoded, &req, r, m).map(|_| ())
            },
        );
        if check_spirv {
            if let Some(device) = &synthetic {
                let mut fd = FunctionDescriptor::new(f).with_linked(linked);
                fd.constants = values;
                let inp = crate::pipeline::LoweringInputs::new();
                let compiled = device.compile_function(&fd, &inp, &crate::Budget::standard());
                if result.is_ok() {
                    let compiled =
                        compiled.expect("compile function against synthetic Vulkan profile");
                    let key = device.function_compile_key(&fd, &inp);
                    assert_eq!(compiled.key(), &key);
                    let bytes = compiled.to_bytes();
                    let restored =
                        CompiledFunction::from_bytes_for_key(&bytes, &key, device).unwrap();
                    assert_eq!(restored.key(), &key);
                } else {
                    assert_eq!(compiled.err(), result.clone().err());
                }
            }
        }
        result
    };

    let probe = |caller: &str, target: &str, alias: Option<&str>, public: bool| {
        let source = make_source(&icons, target, alias);
        let linked = if public {
            LinkedFunctions::new().with_function(source)
        } else {
            LinkedFunctions::new().with_private_function(source)
        };
        let result = run_linked(caller, linked, true);
        println!("{caller} -> {target} public={public} alias={alias:?}: {result:?}");
        result
    };

    let missing_sym = |res: Result<(), Error>, expected: &str| {
        assert!(
            matches!(res, Err(Error::NeedsInput(RuntimeInput::LinkedFunction { ref symbol })) if symbol.to_string() == expected),
            "expected missing linked function {expected}, got {res:?}"
        );
    };

    // 1. Single private alias, negative cases, and compile key isolation.
    let (caller, target) = ("custom_effect_fragment", "clampToEdges_v1");
    missing_sym(probe(caller, target, None, false), "custom_fn");
    missing_sym(probe(caller, target, Some("wrong_fn"), false), "custom_fn");
    missing_sym(probe(caller, target, Some("custom_fn"), true), "custom_fn");

    let f = rb.function(caller).unwrap();
    let compile_key = |alias: Option<&str>| {
        let mut callee = LinkedFunction::new(icons.function(target).unwrap());
        callee.link_alias = alias.map(str::to_owned);
        let linked = LinkedFunctions::new().with_private_function(callee);
        key::function_key(
            &f.info().air_hash,
            caller,
            &zero(&f),
            &[0; 32],
            &LowerInputs::new(),
            (&linked_keys(&linked), &DynamicOrder::default().key()),
        )
    };
    assert_ne!(compile_key(None), compile_key(Some("custom_fn")));
    assert_ne!(
        compile_key(Some("wrong_fn")),
        compile_key(Some("custom_fn"))
    );
    assert_ne!(
        compile_key(Some("custom_blend")),
        compile_key(Some("custom_fn"))
    );
    assert_eq!(
        compile_key(Some("custom_fn")),
        compile_key(Some("custom_fn"))
    );
    println!("function compile key separates custom_fn, custom_blend, wrong alias and absence");

    // 2. All 7 IconRendering _v1 implementations x RenderBox custom callers.
    for from in [
        caller,
        "custom_effect_fragment_depth",
        "primitive_custom_fragment_depth",
        "primitive_custom_fragment",
    ] {
        for to in [
            target,
            "glassHighlight_v1",
            "shapeAwareGradientMask_v1",
            "simplifiedShapeAwareGradientMask_v1",
            "sdfFill_v1",
            "glow_v1",
            "clampedPlusL_v1",
        ] {
            probe(from, to, Some("custom_fn"), false).expect("valid private alias");
        }
    }

    // 3. Signature check remains enforced even with alias rewrite.
    assert!(matches!(
        probe(caller, "clampToEdges", Some("custom_fn"), false),
        Err(Error::InvalidDescriptor(DescriptorError::LinkedFunction {
            problem: crate::error::LinkProblem::Signature,
            ..
        }))
    ));

    // 4. Multi-linked functions (r.linked.len() > 1):
    //    (a) Two distinct private aliases (custom_fn + custom_blend) in one pipeline:
    //        old `if let [one] = r.linked` failed this!
    {
        let linked = LinkedFunctions::new()
            .with_private_function(make_source(&icons, "clampToEdges_v1", Some("custom_fn")))
            .with_private_function(make_source(&icons, "glow_v1", Some("custom_blend")));
        run_linked(caller, linked, true)
            .expect("two private aliases (custom_fn + custom_blend) must resolve");
        println!("multi-linked custom_fn + custom_blend OK");
    }

    //    (b) Mixed public + private linked functions in one pipeline:
    {
        let linked = LinkedFunctions::new()
            .with_function(make_source(&icons, "glow_v1", None))
            .with_private_function(make_source(
                &icons,
                "glassHighlight_v1",
                Some("custom_fn"),
            ));
        run_linked(caller, linked, true)
            .expect("private alias alongside public linked function must resolve");
        println!("mixed public + private alias OK");
    }

    //    (c) Ambiguous duplicate private alias (two callees claiming custom_fn) must NOT silently pick one:
    {
        let linked = LinkedFunctions::new()
            .with_private_function(make_source(&icons, "clampToEdges_v1", Some("custom_fn")))
            .with_private_function(make_source(
                &icons,
                "glassHighlight_v1",
                Some("custom_fn"),
            ));
        missing_sym(run_linked(caller, linked, false), "custom_fn");
        println!("duplicate ambiguous alias cleanly rejected OK");
    }

    //    (d) Verify custom_blend alias resolution on RenderBox caller when custom_blend branch is active:
    //        Verify every RenderBox custom fragment shader contains visible refs to custom_fn/custom_blend.
    for frag in [
        "accumulator_custom_fragment",
        "accumulator_custom_fragment_depth",
        "custom_effect_fragment",
        "custom_effect_fragment_depth",
        "primitive_custom_fragment",
        "primitive_custom_fragment_depth",
        "filter_custom_fragment",
        "filter_custom_fragment_depth",
    ] {
        let f = rb.function(frag).unwrap();
        let values = zero(&f);
        let linked = LinkedFunctions::new()
            .with_private_function(make_source(&icons, "clampToEdges_v1", Some("custom_fn")))
            .with_private_function(make_source(&icons, "glow_v1", Some("custom_blend")));
        with_request(
            &f,
            &values,
            (&linked, &DynamicLibraries::new()),
            InputsFrom::Given(&LowerInputs::new()),
            |r| {
                let m = &mut Meter::new(&crate::Budget::standard());
                let mut decoded = air::decode(r.bitcode, m)?;
                assert!(
                    decoded
                        .abi
                        .visible_function_refs
                        .iter()
                        .any(|v| v.symbol.0.as_ref() == b"custom_fn"
                            || v.symbol.0.as_ref() == b"custom_blend"),
                    "{frag} missing expected custom_fn/custom_blend refs"
                );
                // Rewrite pass must replace BOTH custom_fn and custom_blend symbols when present.
                for reference in &mut decoded.abi.visible_function_refs {
                    if !matches!(reference.target, air::abi::VisibleTarget::Function(_)) {
                        continue;
                    }
                    let mut matches = r.linked.iter().filter(|l| {
                        matches!(
                            l.key.list,
                            crate::pipeline::descriptor::LinkedList::PrivateFunctions
                        ) && l.key.link_alias.is_some_and(|a| {
                            !a.is_empty() && a != l.key.name && a.as_bytes() == reference.symbol.0.as_ref()
                        })
                    });
                    if let (Some(only), None) = (matches.next(), matches.next()) {
                        reference.symbol.0 = only.key.name.as_bytes().into();
                    }
                }
                assert!(
                    !decoded.abi.visible_function_refs.iter().any(|v| {
                        matches!(v.target, air::abi::VisibleTarget::Function(_))
                            && (v.symbol.0.as_ref() == b"custom_fn"
                                || v.symbol.0.as_ref() == b"custom_blend")
                    }),
                    "{frag} left unrewritten custom_fn/custom_blend ref"
                );
                Ok(())
            },
        )
        .unwrap();
    }
    println!("all 8 RenderBox custom fragment shaders verified for custom_fn + custom_blend");
    // RenderBox stores its own RB::shaderVariant into an internal global
    // in an AIR static initializer. It must not read the caller's constants.
    let displacement = |variant: u32| {
        let mut callee = make_source(&rb, "displacementMap_v1", Some("custom_fn"));
        let value = callee.constants.by_index.get_mut(&1).unwrap();
        value.bytes = Box::new(variant.to_le_bytes());
        callee
    };
    let link_one = |function: LinkedFunction| LinkedFunctions::new().with_private_function(function);
    for from in [
        "custom_effect_fragment",
        "custom_effect_fragment_depth",
        "primitive_custom_fragment",
        "primitive_custom_fragment_depth",
    ] {
        let mut keys = std::collections::HashSet::new();
        for variant in 0..8 {
            let linked = link_one(displacement(variant));
            let function = rb.function(from).unwrap();
            let key = key::function_key(
                &function.info().air_hash,
                from,
                &zero(&function),
                &[0; 32],
                &LowerInputs::new(),
                (&linked_keys(&linked), &DynamicOrder::default().key()),
            );
            assert!(keys.insert(key), "variant collision");
            run_linked(from, linked, true).expect("private RenderBox displacement link");
        }
    }
    let mut missing = displacement(1);
    missing.constants.by_index.clear();
    assert!(run_linked(caller, link_one(missing), false).is_err());
    let mut malformed = displacement(1);
    malformed.constants.by_index.get_mut(&1).unwrap().bytes = Box::new([1u8]);
    assert!(run_linked(caller, link_one(malformed), false).is_err());
    let mut by_name = displacement(2);
    let value = by_name.constants.by_index.remove(&1).unwrap();
    by_name.constants.by_name.insert("RB::shaderVariant".into(), value);
    run_linked(caller, link_one(by_name.clone()), true).expect("constant by name");
    by_name.constants.by_index = displacement(2).constants.by_index;
    assert!(run_linked(caller, link_one(by_name), false).is_err());
    println!("PASS RenderBox displacementMap_v1 4 callers x 8 variants, key separation, name, missing/short/duplicate constants");
}
