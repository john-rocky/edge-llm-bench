# Adds the bench's several-pass program to the CMake project that builds the maker's one-pass program, without a
# changed line in either: CMake reads this file right after that project's project() call when the build names it,
#   examples/models/llama of the tag (llama_main):       -DCMAKE_PROJECT_llama_runner_INCLUDE=<this file>
#   scripts/executorch/gemma4_runner (gemma4_e2e_runner): -DCMAKE_PROJECT_gemma4_e2e_runner_INCLUDE=<this file>
# and at the end of that project makes a second program of the first one's sources (its main() replaced by ours),
# include folders, definitions, compile and link options and libraries. So whatever the maker's program is built and
# linked with, ours is too. android/scripts/build_executorch_llama_main.sh uses it (ET_RUNNERS).
set(BENCH_PASSES_DIR "${CMAKE_CURRENT_LIST_DIR}")

function(bench_passes_program maker main program)
  if(NOT TARGET ${maker})
    message(FATAL_ERROR "passes.cmake: ${PROJECT_NAME} has no target ${maker}")
  endif()
  get_target_property(_sources ${maker} SOURCES)
  set(_rest ${_sources})
  list(FILTER _rest EXCLUDE REGEX "(^|/)${main}$")
  list(LENGTH _sources _all)
  list(LENGTH _rest _kept)
  math(EXPR _dropped "${_all} - ${_kept}")
  if(NOT _dropped EQUAL 1)
    message(FATAL_ERROR "passes.cmake: ${maker} is not built from one ${main} (${_sources})")
  endif()
  add_executable(${program} "${BENCH_PASSES_DIR}/${program}.cpp" ${_rest})
  foreach(_property INCLUDE_DIRECTORIES COMPILE_DEFINITIONS COMPILE_OPTIONS COMPILE_FEATURES COMPILE_FLAGS LINK_LIBRARIES
                    LINK_OPTIONS LINK_FLAGS LINK_FLAGS_RELEASE LINK_DIRECTORIES C_STANDARD CXX_STANDARD CXX_STANDARD_REQUIRED
                    CXX_EXTENSIONS CXX_VISIBILITY_PRESET VISIBILITY_INLINES_HIDDEN POSITION_INDEPENDENT_CODE
                    INTERPROCEDURAL_OPTIMIZATION INTERPROCEDURAL_OPTIMIZATION_RELEASE)
    get_target_property(_value ${maker} ${_property})
    if(NOT "${_value}" STREQUAL "_value-NOTFOUND")
      set_target_properties(${program} PROPERTIES ${_property} "${_value}")
    endif()
  endforeach()
endfunction()

if(PROJECT_NAME STREQUAL "llama_runner")
  cmake_language(DEFER CALL bench_passes_program llama_main main.cpp et_llama_passes)
elseif(PROJECT_NAME STREQUAL "gemma4_e2e_runner")
  cmake_language(DEFER CALL bench_passes_program gemma4_e2e_runner e2e_runner.cpp et_gemma4_passes)
else()
  message(FATAL_ERROR "passes.cmake: no several-pass program for the project ${PROJECT_NAME}")
endif()
