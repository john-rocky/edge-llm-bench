# build_llama_main_mac.sh and build_passes_mac.sh include this in each CMake project of a Linux package.
set(CMAKE_SKIP_RPATH ON CACHE BOOL "Use only system libraries at runtime")
# The Llama example links its own library statically on every system but Linux. A package of single files needs that here too.
# A second copy of the function would call itself.
if(NOT COMMAND _add_library)
  function(add_library name)
    if(name STREQUAL "llama_runner" AND "${ARGV1}" STREQUAL "SHARED" AND NOT "IMPORTED" IN_LIST ARGN)
      list(REMOVE_AT ARGN 0)
      _add_library(llama_runner STATIC ${ARGN})
    else()
      _add_library(${name} ${ARGN})
    endif()
  endfunction()
endif()
